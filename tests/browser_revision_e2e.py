"""Only synthetic manuscripts. Ensure decisions never enter the assistant's granted report."""

import os
from pathlib import Path
import secrets

from playwright.sync_api import expect
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    loc = page.locator
    page.goto(base, wait_until="domcontentloaded")
    expect(loc('#primary-project-select option[value="default"]')).to_have_count(1)
    loc("#nav-evidence").click()
    loc("#ev-more-btn").click()
    loc("#ev-research").click()
    loc("#paper-name").fill("合成研究")
    loc("#paper-question").fill("如何区分完成培训与实际就业？")
    loc("#paper-create").click()
    expect(loc("#paper-book")).to_contain_text("合成研究")
    loc("#paper-audit summary").first.click()
    old = "本文认为春班部分学员领证，实际到岗仍待核实。[^p]\n但甲姓名没有参加。\n[^p]: 发证名册"
    new = "本文认为春班所有学员均已正式上岗。"
    new += "".join(f"\n第{i}批参与者取得证书。" for i in range(1, 12))
    for key, text in (("file", new), ("before", old)):
        loc("#paper-" + key).set_input_files(
            dict(name=key + ".md", mimeType="text/markdown", buffer=text.encode())
        )
    loc("#paper-mask").fill("甲姓名")
    loc("#paper-focus").fill("没有这样的句子")
    loc("#paper-compare").click()
    expect(loc(".paper-research .ev-error")).to_contain_text("唯一")
    loc("#paper-focus").fill("部分学员领证")
    loc("#paper-compare").click()
    pairs = loc("#paper-pairs")
    expect(pairs).to_contain_text("指定核心原句")
    expect(pairs).to_contain_text("出处缺失")
    expect(pairs).to_contain_text("反例与分歧")
    expect(loc("#paper-result")).not_to_contain_text("甲姓名")
    loc("#paper-order").select_option("sources")
    expect(pairs.locator("article")).to_have_count(1)
    el = pairs.locator("input").first
    el.fill("只保存在本次复核单的个人说明")
    pairs.locator("select").first.select_option(label="待补证")
    loc("#paper-order").select_option("all")
    loc("#paper-next-change").click()
    loc("#paper-prev-change").click()
    expect(el).to_have_value("只保存在本次复核单的个人说明")
    for w, h in ((1360, 900), (940, 820), (446, 820), (850, 760)):
        page.set_viewport_size(dict(width=w, height=h))
        pairs.locator("article").first.evaluate('e=>e.scrollIntoView({block:"center"})')
        page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))")
        assert page.evaluate("""()=>[...document.querySelectorAll('.paper-research,.paper-boundary,.paper-research .ev-dialog-body,.paper-boundary .paper-tools,.paper-sides')]
            .every(el=>el.scrollWidth<=el.clientWidth+1)""")
        page.wait_for_function("""narrow => {
          const paper = document.querySelector('.paper-research[open]');
          const cards = paper?.querySelectorAll('#paper-pairs .paper-sides > div');
          if (!cards?.length) return false;
          const a=cards[0].getBoundingClientRect(), b=cards[1].getBoundingClientRect();
          return narrow ? paper.clientWidth <= 420 && b.top >= a.bottom : b.left >= a.right;
        }""", arg=w == 446)
        expect(el).to_have_value("只保存在本次复核单的个人说明")
        if folder := os.environ.get("REVISION_SHOTS"):
            page.screenshot(path=str(Path(folder) / f"revision-{w}.png"))
    with page.expect_download() as dl:
        loc("#paper-save-review").click()
    text = dl.value.path().read_text(encoding="utf8")
    assert "待补证" in text and "个人说明" in text and "甲姓名" not in text
    token = secrets.token_hex(32)

    def req(tool, **args):
        res = page.request.post(
            base + "/api/evidence/research/bridge",
            data=dict(tool=tool, project="default", session=token, args=args),
        )
        assert res.ok
        return res.json()

    assert not req("get_research_brief")["authorized"]
    loc("#paper-refresh").click()
    expect(loc("#paper-connection")).to_be_visible()
    loc("#paper-share").check()
    loc("#paper-grant").click()
    expect(loc("#paper-message")).to_contain_text("已授权")
    version = req("get_research_brief")["manuscript_version"]
    section = req("audit_manuscript_citations", version=version, section="revision")
    assert section["revision"][0]["focused"]
    assert "个人说明" not in str(section) and "甲姓名" not in str(section)
    loc("#paper-mask").fill("另一次选择")
    expect(loc("#paper-pairs")).to_have_count(0)
    loc("#paper-access summary").first.click()
    loc("#paper-stop").click()
    expect(loc("#paper-message")).to_contain_text("已停止")
    assert not req("get_research_brief")["authorized"]
    assert not requests
    print("PASS: focus, footnotes, removed counterexample, pagination, export and scoped manuscript review")


if __name__ == "__main__":
    main(exercise)
