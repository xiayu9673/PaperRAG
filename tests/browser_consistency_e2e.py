"""Two real workspace entrances, isolated synthetic interviews and no external requests."""

import json
import os
import wave
from pathlib import Path

from playwright.sync_api import expect

from paper_rag.config import set_llm_config
from paper_rag.consistency.offline import restore
from paper_rag.review_core import ReviewCore
from tests.browser_menus import evidence_action, review_action
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    root = engine.config.primary_dir / "default"
    first = "河道访谈甲.txt"
    second = "河道访谈乙.txt"
    a = "南湖码头在2021年第一次开放。"
    b = "南湖码头到2023年才第一次开放。"
    (root / first).write_text(
        "说话人 1 00:00:03\n" + a + "\n说话人 2 00:00:15\n临时站名是青何村。我说的开放是首次让公众进场。",
        encoding="utf8",
    )
    (root / second).write_text(
        "受访者 00:00:23\n" + b + "\n受访者 00:00:40\n其他段落不在选段范围内。", encoding="utf8"
    )
    policy = root / "03_政策与档案"
    policy.mkdir(exist_ok=True)
    (policy / "公示.txt").write_text("南湖码头应当在2021年开放。", encoding="utf8")
    (root.parent / "对照").mkdir()
    assert not engine.sync_primary().errors
    c = ReviewCore(engine)
    scope = {"project": "default", "rel_path": first}
    scope["version"] = c.handle("open", scope)["version"]
    pub = c.handle("confirm", scope)["published_id"]
    price = {"provider": "openai_compatible", "model": "demo", "base_url": "https://example.test/v1"}
    set_llm_config(engine.config.config_path, **price, api_key="synthetic-demo")
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator

    def click(name):
        loc(f'dialog.cx [data-cross="{name}"]').first.click()

    def shot(label):
        if path := os.getenv("PAPER_CROSS_SHOTS"):
            page.screenshot(path=str(Path(path) / (label + ".png")))

    def width():
        assert not page.evaluate("""()=>[...document.querySelectorAll(
            '.cx[open],#cx-main,#cx-list,#cx-detail,.cx-quotes,.cx-grid,.cx-summary,.cx-form,.main-canvas,#review-reader-head'
        )].some(el=>el.clientWidth>0&&el.scrollWidth>el.clientWidth+1)""")

    loc("#nav-cleaning").click()
    loc(f'#review-files [data-file="{first}"]').click()
    review_action(page, "consistency")
    expect(loc("dialog.cx[open]")).to_be_visible()
    page.keyboard.press("Escape")
    expect(loc("#review-more-btn")).to_be_focused()
    review_action(page, "consistency")
    expect(loc("#cx-selected")).to_contain_text("已选 1 份")
    expect(loc('[data-cross="create"]')).to_be_disabled()
    expect(loc(".cx-file").filter(has_text=second).locator(".cx-config")).to_be_hidden()
    loc(".cx-file").filter(has_text=second).locator('[data-cross="units"]').click()
    loc('[data-unit="0"]').check()
    click("use")
    expect(loc("#cx-selected")).to_contain_text("已选 2 份")
    loc("#cx-main details summary").click()
    loc(".cx-file").filter(has_text="公示.txt").locator('[data-cross="units"]').click()
    loc('[data-unit="0"]').check()
    click("use")
    expect(loc("#cx-selected")).to_contain_text("1 份档案")
    loc("#cx-label").fill("码头开放时间")
    page.set_viewport_size({"width": 1024, "height": 820})
    width()
    shot("select")
    click("create")
    expect(loc("#cx-list")).to_contain_text("事件时间")
    expect(loc("#cx-detail")).to_contain_text("忠实校对稿")
    expect(loc("#cx-detail")).to_contain_text("原始转录")
    expect(loc("#cx-detail")).not_to_contain_text("其他段落")
    for w, h in [(1360, 900), (1024, 820), (940, 820), (850, 760)]:
        page.set_viewport_size(dict(width=w, height=h))
        width()
        shot(f"pair-{w}")
    click("new")
    expect(loc("#cx-search")).to_be_visible()
    click("pairs")
    expect(loc("#cx-detail")).to_contain_text("事件时间")
    click("manual")
    if loc("#cx-text0").input_value() != a:
        loc("#cx-doc0").select_option("S2")
        loc("#cx-doc1").select_option("S1")
    for i, value in [(0, "2021年"), (1, "2023年")]:
        loc(f"#cx-text{i}").evaluate(
            "(t,s)=>{const i=t.value.indexOf(s);t.setSelectionRange(i,i+s.length)}", value
        )
    loc("#cx-kind").select_option("T")
    click("add")
    expect(loc("#cx-detail mark")).to_have_count(2)
    expect(loc("#cx-detail mark").filter(has_text="2021年")).to_have_count(1)
    expect(loc("#cx-detail mark").filter(has_text="2023年")).to_have_count(1)
    page.set_viewport_size(dict(width=1280, height=860))
    width()
    shot("manual")
    expect(loc(".cx-quotes section").first.locator("mark")).to_have_text("2021年")
    side = loc(".cx-quotes section").filter(has_text="2021年")
    side.locator('[data-cross="context"]').click()
    expect(side.locator(".cx-context")).to_contain_text("青何村")
    side.locator('[data-cross="locate"]').click()
    expect(loc(".rv-active .rv-body mark")).to_have_text("2021年")
    expect(loc("#review-consistency")).to_have_text("返回跨访谈核对")
    review_action(page, "consistency")
    with page.expect_file_chooser(timeout=4500) as chooser:
        side.locator('[data-cross="listen"]').click()
    audio = engine.config.config_path.parent / "合成无声录音.wav"
    with wave.open(str(audio), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(1)
        wav.setframerate(8000)
        wav.writeframes(bytes([128]) * 8000 * 30)
    chooser.value.set_files(audio)
    page.wait_for_function(
        """()=>{const a=document.querySelector('#review-audio');
        return !a.paused && !a.seeking && a.currentTime>=3 && a.currentTime<7}""",
        timeout=6000,
    )
    loc("#review-audio").evaluate("a=>a.pause()")
    expect(loc(".rv-active .rv-body mark")).to_have_text("2021年", timeout=1500)
    review_action(page, "consistency")
    click("attach")
    loc("#cx-doc2").select_option(label=first)
    loc("#cx-unit2").select_option(index=1)
    loc("#cx-purpose").select_option("stage")
    quote = "首次让公众进场"
    loc("#cx-text2").evaluate(
        "(t,s)=>{const pos=t.value.indexOf(s);t.setSelectionRange(pos,pos+s.length)}", quote
    )
    width()
    shot("picker")
    click("link")
    expect(loc(".cx-basis")).to_contain_text(quote)
    expect(loc(".cx-basis")).not_to_contain_text("青何村")
    loc(".cx-basis summary").click()
    expect(loc(".cx-basis")).to_contain_text("事件")
    for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
        page.set_viewport_size(dict(width=w, height=h))
        width()
        shot(f"basis-{w}")
    click("ref-locate")
    expect(loc(".rv-active .rv-body mark")).to_have_text(quote)
    review_action(page, "consistency")
    expect(loc("[data-dep]")).to_be_checked()
    page.set_viewport_size(dict(width=1280, height=860))
    loc("#cx-choice").select_option("conflict")
    loc("#cx-note").fill("需核对两年间的通行记录。")
    loc("#cx-decision button[type=submit]").click()
    expect(loc("#cx-detail")).to_contain_text("保留分歧")
    expect(loc('[data-cross="promote"]')).to_be_visible()
    shot("reviewed")
    click("promote")
    expect(loc("#cx-main")).to_contain_text("只转存两条主引")
    loc("#cx-name").fill("首通时间有无分歧")
    click("confirm")
    expect(loc('[data-cross="evidence"]')).to_have_count(1)
    click("evidence")
    expect(loc("#ev-message")).to_contain_text("2 份资料 · 2 条摘录")
    expect(loc("#ev-detail")).to_contain_text("矛盾证据")
    expect(loc("#ev-comparisons button")).to_be_visible()
    loc("#ev-comparisons button").first.click()
    expect(loc(".cx-basis")).to_contain_text(quote)
    page.keyboard.press("Escape")
    loc("#ev-detail [data-pair]").click()
    expect(loc("dialog .ev-pair")).to_contain_text("2021年")
    expect(loc("dialog .ev-pair")).to_contain_text("2023年")
    page.keyboard.press("Escape")
    # Promote a verified pair, code one endpoint, and return without creating a third item.
    loc("#ev-item-code").click()
    loc('.qa-dialog [name="name"]').fill("开通时间分歧")
    loc('.qa-dialog [data-qa="assign"]').click()
    expect(loc(".qa-dialog[open]")).to_have_count(0)
    loc("#ev-qa").click()
    expect(loc("#qa-list .qa-entry")).to_have_count(2)
    loc("#qa-list .qa-entry").filter(has_text="开通时间分歧").click()
    loc('.qa-dialog [data-qa="evidence"]').click()
    expect(loc("#ev-detail")).to_contain_text("矛盾证据")
    loc("#ev-comparisons button").first.click()
    expect(loc(".cx-basis")).to_contain_text(quote)
    page.keyboard.press("Escape")
    evidence_action(page, "consistency")
    expect(loc("#cx-detail")).to_contain_text("保留分歧")
    click("export")
    expect(loc("#cx-with-support")).not_to_be_checked()
    loc("#cx-with-support").check()
    for mode in ("html", "json"):
        with page.expect_download() as req:
            click(mode)
        value = req.value.path().read_text(encoding="utf-8")
        assert "2021年" in value and "2023年" in value and "其他段落" not in value
        assert quote in value
        if mode == "json":
            assert restore(json.loads(value))["summary"]["pairs"] >= 2
    click("pairs")
    assert not requests
    result = page.request.post(
        base + "/api/review/job_price",
        headers={"Origin": base},
        data=dict(price, input=1, output=2, currency="CNY"),
    )
    assert result.ok
    click("target")
    loc("#cx-client").select_option("api")
    expect(loc("[data-share-ref]")).not_to_be_checked()
    loc("[data-share-ref]").check()
    loc("#cx-supplement").select_option("directory")
    click("preview")
    expect(loc("#cx-permission")).to_contain_text(quote)
    expect(loc("#cx-permission")).not_to_contain_text("青何村")
    expect(loc("#cx-permission")).not_to_contain_text("第一次开放")
    expect(loc("#cx-permission")).not_to_contain_text("通行记录")
    expect(loc("#cx-permission")).to_contain_text("2 次请求")
    loc("#cx-permission summary").click()
    width()
    shot("grant")
    loc("#cx-limit").fill("1")
    expect(loc('[data-cross="start"]')).to_have_count(0)
    click("preview")
    expect(loc("#cx-error")).to_contain_text("预算")
    click("pairs")
    click("unlink")
    click("withdraw")
    expect(loc("#cx-detail")).to_contain_text("需重新判断")
    expect(loc('[data-cross="promote"]')).to_have_count(0)
    assert not requests
    click("agent")
    loc("#cx-client").select_option("antigravity")
    expect(loc("#cx-model")).to_have_value("gemini-4-neon-high")
    loc("#cx-client").select_option("api")
    click("preview")
    expect(loc("#cx-permission")).to_contain_text("example.test")
    expect(loc("#cx-model-row")).to_be_hidden()
    expect(loc("#cx-permission")).not_to_contain_text("其他段落")
    expect(loc("#cx-permission")).not_to_contain_text("应当")
    loc("#cx-policy").check()
    click("preview")
    expect(loc("#cx-permission")).to_contain_text("应当")
    loc("#cx-policy").uncheck()
    loc("#cx-mode").select_option("local")
    expect(loc('[data-cross="start"]')).to_have_count(0)
    assert not requests
    click("preview")
    click("start")
    expect(loc("#cx-progress")).to_contain_text("缺段", timeout=9000)
    click("log")
    expect(loc("#cx-main")).to_contain_text("本批失败")
    assert len(requests) == 1 and "其他段落" not in str(requests)
    page.keyboard.press("Escape")
    expect(loc("#ev-more-btn")).to_be_focused()
    evidence_action(page, "consistency")
    click("manual")
    loc("#cx-doc1").select_option("S3")
    loc("#cx-kind").select_option("R")
    click("add")
    policy_side = loc(".cx-quotes section").filter(has_text="应当")
    policy_side.locator('[data-cross="locate"]').click()
    expect(loc("#drawer-tab-preview .ev-reading mark")).to_contain_text("应当")
    page.keyboard.press("Escape")
    expect(loc("#ev-more-btn")).to_be_visible()
    c.handle("unconfirm", scope)
    evidence_action(page, "consistency")
    loc("#cx-filter").select_option("stale")
    expect(loc("#cx-detail")).to_contain_text("来源已变化")
    expect(loc("[data-cross='promote']")).to_have_count(0)
    page.keyboard.press("Escape")
    assert (root / first).read_text(encoding="utf8").find(a) > 0 and len(requests) == 1
    assert pub and not c.handle("open", scope)["confirmed"]
    print(
        "PASS: both workbenches, subset and versions, short quotes, return, decisions, evidence, export, privacy and revocation"
    )


if __name__ == "__main__":
    main(exercise)
