"""Cross-paragraph reading and temporary author decisions in a disposable Studio."""

import os
from pathlib import Path
import secrets

from playwright.sync_api import expect
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator
    expect(loc('#primary-project-select option[value="default"]')).to_have_count(1)
    loc("#nav-evidence").click()
    loc("#ev-more-btn").click()
    loc("#ev-research").click()
    loc("#paper-name").fill("村庄公共服务与劳动节奏")
    loc("#paper-create").click()
    expect(loc("#paper-book")).to_contain_text("村庄公共服务")
    loc("#paper-audit summary").first.click()
    focus = "本文认为晚餐延时使村内所有采茶工都能赶上晚饭。"
    middle = "\n".join(
        f"乡村年记第{i}卷。" + ("调查员核对了集市沿革和历年交通图。" * 9) for i in range(680)
    )
    both = f"## 第一章 核心发现\n{focus}\n## 第二章 背景资料\n{middle}\n## 第三章 虚构南村的例外\n"
    before = (
        both
        + "然而供餐调整后，虚构南村仍有四名采茶工下山太晚，未能赶上晚餐。[^a]\n[^a]: 虚构南村跟访簿第七页"
    )
    after = both + "供餐调整后，六名采茶工在晚饭时到店。"
    # Give further groups independent of the example so filtering can be
    # checked before and after a decision, without a service or model.
    for i in range(3):
        before += f"\n另有供餐调整的第{i}批观察未核实。"
        after += f"\n另有供餐调整的第{i}批观察已核实。"

    def send(field, text):
        loc("#paper-" + field).set_input_files(
            dict(name=field + ".md", mimeType="text/markdown", buffer=text.encode())
        )

    send("before", before)
    send("file", after)
    loc("#paper-focus").fill(focus)
    loc(".paper-terms summary").click()
    loc("#paper-aliases").fill("晚餐延时=供餐调整")
    loc("#paper-mask").fill("虚构南村")
    loc("#paper-compare").click()
    box = loc("#paper-argument")
    expect(box).to_contain_text("指定核心原句")
    expect(box).to_contain_text("反例移除或改写")
    expect(box).to_contain_text("第 685 段")
    expect(box).to_contain_text("〔已遮蔽〕")
    expect(loc("#paper-result")).not_to_contain_text("虚构南村")
    expect(box.locator("select")).to_have_value("0")
    for width, height in [(1360, 900), (940, 820), (850, 760)]:
        page.set_viewport_size(dict(width=width, height=height))
        box.evaluate('e=>e.scrollIntoView({block:"center"})')
        page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))")
        assert page.evaluate("""()=>[...document.querySelectorAll('.paper-research,.paper-links,.paper-research .ev-dialog-body,.paper-links .paper-tools,.paper-sides')]
            .every(el=>el.scrollWidth<=el.clientWidth+1)""")
        if folder := os.environ.get("ARGUMENT_SHOTS"):
            page.screenshot(path=str(Path(folder) / f"argument-{width}.png"))
    loc("#paper-link-filter").select_option("left")
    box.locator("input").fill("内部待查不同收工时段")
    box.locator("select").select_option(label="收窄适用范围")
    loc("#paper-link-next").click()
    expect(loc("#paper-link-count")).to_contain_text("1 /")
    loc("#paper-link-filter").select_option("focus")
    expect(box.locator("input")).to_have_value("内部待查不同收工时段")
    with page.expect_download() as dl:
        loc("#paper-link-save").click()
    text = dl.value.path().read_text(encoding="utf8")
    assert "收窄适用范围" in text and "内部待查" in text and "虚构南村" not in text

    token = secrets.token_hex(32)

    def req(name, **args):
        r = page.request.post(
            base + "/api/evidence/research/bridge",
            data=dict(tool=name, project="default", session=token, args=args),
        )
        assert r.ok
        return r.json()

    assert not req("get_research_brief")["authorized"]
    loc("#paper-refresh").click()
    expect(loc("#paper-share")).to_be_visible()
    loc("#paper-share").check()
    expect(loc("#paper-share-argument")).not_to_be_checked()
    loc("#paper-share-argument").check()
    loc("#paper-grant").click()
    expect(loc("#paper-message")).to_contain_text("已授权")
    grant = req("get_research_brief")
    assert grant["can_read_argument"]
    payload = req("audit_manuscript_citations", version=grant["manuscript_version"], section="argument")
    assert payload["argument"] and "内部待查" not in str(payload) and "虚构南村" not in str(payload)
    loc("#paper-access summary").first.click()
    loc("#paper-stop").click()
    expect(loc("#paper-message")).to_contain_text("已停止")
    assert not req("get_research_brief")["authorized"]
    loc("#paper-audit summary").first.click()
    send("file", both + "但晚餐延时也有例外。")
    loc("#paper-compare").click()
    expect(loc("#paper-range")).to_be_visible()
    expect(loc("#paper-passages article")).to_have_count(24)
    loc("#paper-later").click()
    expect(loc("#paper-range-count")).to_contain_text("25–48")
    assert not requests
    print(
        "PASS: long manuscript, distant counterexample, masks, alias, choices, export, pagination, explicit sharing and revocation"
    )


if __name__ == "__main__":
    main(exercise)
