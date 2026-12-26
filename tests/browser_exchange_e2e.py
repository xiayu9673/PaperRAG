"""Drive real downloads, disconnected independent pages and a revocable comparison."""

import json
import os
import tempfile
from pathlib import Path

import httpx
from playwright.sync_api import expect

from paper_rag.qualitative import refi
from tests.browser_menus import select_panel
from tests.browser_research_e2e import main
from tests.test_qualitative_exchange import Desk


def seed(engine, base):
    cfg = engine.config
    here = cfg.primary_dir / "default"
    there = cfg.primary_dir / "对照项目"
    there.mkdir()
    first = "𠮷在村里说，材料送了。材料送了。"
    second = "还要我自己再跑一次。"
    (here / "甲.txt").write_text(
        first + "\n\n" + second + "\n\n禁止发送的上下文", "utf8"
    )
    (there / "乙.txt").write_text("不公开的项目原话", "utf8")
    with httpx.Client(base_url=base, trust_env=False, timeout=30) as c:
        a = Desk(c, cfg, "default")
        b = Desk(c, cfg, "对照项目")
        one = a.save("甲.txt", first)
        two = a.save("甲.txt", second)
        code = a.create("本人往返", definition="本人实际出行", example="隐藏的个人例子")
        a.create("协助递交")
        a.assign(two, code, memo="保密意见")
        a.case("甲村", [one, two])
        item = b.save("乙.txt", "不公开的项目原话")
        other = b.create("到场", definition="本人出现在现场")
        b.assign(item, other)
        b.case("乙村", [item])
    return code, other


def exercise(page, engine, base, requests):
    a, b = seed(engine, base)
    loc = page.locator

    def q(k):
        return loc('[data-qa="' + k + '"]:visible').last

    def field(k):
        return loc('dialog[open] [name="' + k + '"]').last

    def switch(k):
        loc('[data-share="' + k + '"]').click()

    def confirm():
        loc('dialog.action-dialog [value="ok"]').click()

    def shot(tag):
        for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
            page.set_viewport_size({"width": w, "height": h})
            page.mouse.move(1, 1)
            bad = page.evaluate(
                """()=>[...document.querySelectorAll('#qa-workbench,.qc-host,.qc-nav,.qc-main,.qc-index,.qs-host,.qs-sheet,.qs-projects,dialog[open],.ev-dialog-body,dialog[open] footer')].filter(x=>x.clientWidth&&x.scrollWidth>x.clientWidth+2).map(x=>[x.className,x.clientWidth,x.scrollWidth])"""
            )
            assert not bad, (tag, w, bad)
            assert page.evaluate("""()=>{const a=document.querySelector('#btn-open-settings'),b=document.querySelector('#btn-notifications'),s=document.querySelector('.sidebar-scroll');
              return (innerHeight<820||s.scrollHeight<=s.clientHeight+1)&&Math.abs(a.offsetWidth-b.offsetWidth)<=1&&
              [...document.querySelectorAll('dialog[open] footer')].every(e=>e.getBoundingClientRect().bottom<=innerHeight+1)}""")
            if w in (1360, 850) and os.getenv("QA_SHOTS"):
                page.screenshot(
                    path=str(Path(os.environ["QA_SHOTS"]) / f"exchange-{tag}-{w}.png"),
                    animations="disabled",
                )
        page.set_viewport_size({"width": 1280, "height": 820})

    def download(callback, path, target=page):
        with target.expect_download(timeout=10000) as event:
            callback()
        event.value.save_as(path)
        event.value.delete()

    page.goto(base)
    loc("#nav-evidence").click()
    loc("#ev-qa").click()
    select_panel(page, "exchange")
    expect(loc(".qs-sheet")).to_contain_text("REFI-QDA")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for ext in ("qdc", "qdpx"):
            q(ext).click()
            if ext == "qdpx":
                q("select-items").click()
                field("cases").select_option("alias")
            q("preview").click()
            expect(loc("dialog[open]").last).to_contain_text("2 个编码")
            file = folder / ("sample." + ext)
            download(q("generate").click, file)
            obj = refi.load(file.read_bytes(), ext)
            assert len(obj["codes"]) == 2 and "保密意见" not in str(obj)
        switch("panel")
        q("new-panel").click()
        field("title").fill("内部编码试验")
        field("question").fill("谁向窗口递交？")
        for label in loc('dialog input[name="codes"]').all():
            label.check()
        q("select-items").click()
        q("prepare-round").click()
        confirm()
        expect(loc(".qs-seats")).to_contain_text("编码者 02")
        for n in (0, 1):
            q(f"packet-{n}").click()
            packet = folder / f"person{n}.html"
            download(confirm, packet)
            html = packet.read_text("utf8")
            for word in (
                "隐藏的个人例子",
                "禁止发送的上下文",
                "内部编码试验",
                "保密意见",
                "甲.txt",
                "Alpha",
                "甲村",
            ):
                assert word not in html
            browser = page.context.browser
            ctx = browser.new_context(
                offline=True,
                accept_downloads=True,
                viewport={"width": 950, "height": 760},
            )
            worker = ctx.new_page()
            errors = []
            network = []
            worker.on(
                "request",
                lambda req, network=network: (
                    network.append(req.url)
                    if req.url.startswith(("http:", "https:"))
                    else None
                ),
            )
            worker.on("pageerror", lambda err, errors=errors: errors.append(str(err)))
            try:
                worker.goto(packet.as_uri())
                expect(worker.locator("#finish")).to_be_disabled()
                if n == 0:
                    worker.evaluate(
                        """()=>{const x=document.querySelector('#text').firstChild,r=document.createRange();r.setStart(x,x.data.lastIndexOf('材料'));r.setEnd(x,x.length);getSelection().removeAllRanges();getSelection().addRange(r)}"""
                    )
                    expect(worker.locator("#range")).to_contain_text("本次引用")
                worker.locator("#code").select_option(label="协助递交")
                worker.locator("#add").click()
                worker.locator("#reason").fill("独立理由" + str(n))
                if n == 0:
                    draft = folder / "draft.json"
                    download(worker.locator("#save").click, draft, worker)
                    worker.reload()
                    worker.locator("#load").set_input_files(draft)
                    expect(worker.locator("#reason")).to_have_value("独立理由0")
                    if os.getenv("QA_SHOTS"):
                        worker.screenshot(
                            path=str(
                                Path(os.environ["QA_SHOTS"]) / "exchange-offline.png"
                            )
                        )
                worker.locator("#next").click()
                worker.locator("#none").click()
                final = folder / f"final{n}.json"
                download(worker.locator("#finish").click, final, worker)
                assert json.loads(final.read_text())["final"]
                assert not errors and not network
            finally:
                ctx.close()
            q("collect").click()
            field("vote").set_input_files(final)
            q("verify-vote").click()
            confirm()
            expect(loc(".qs-host")).to_contain_text(f"已交回 {n + 1} / 2")
            expect(loc(".qs-host")).not_to_contain_text("独立理由")
            if not n:
                expect(loc('[data-qa="reveal"]')).to_have_count(0)
        q("reveal").click()
        confirm()
        expect(loc(".qs-compare")).to_contain_text("范围不同")
        expect(loc(".qs-options input")).to_have_count(2)
        shot("independent")
        loc(".qs-options input").first.check()
        loc(".qs-verdict textarea").fill("核对第二次出现的位置")
        q("adopt").click()
        confirm()
        expect(q("undo")).to_be_visible()
        switch("cross")
        loc('.qs-permissions input[name="project"]').last.check()
        loc('.qs-permissions input[name="text"]').first.check()
        q("allow").click()
        confirm()
        loc('.qs-axis input[name="name"]').fill("本人到窗口")
        loc('[name="code-0"]').select_option(a)
        loc('[name="code-1"]').select_option(b)
        loc('[name="mapped"]').check()
        q("compare").click()
        expect(loc(".qs-result")).to_contain_text("分项目结果")
        expect(loc(".qs-result")).not_to_contain_text("乙村")
        expect(loc(".qs-result")).not_to_contain_text("不公开")
        shot("cross")
        q("detail-0-0-0").click()
        expect(loc("dialog[open]")).to_contain_text("我自己再跑")
        page.keyboard.press("Escape")
        q("export").click()
        dest = folder / "compare.csv"
        download(confirm, dest)
        assert "不公开" not in dest.read_text("utf-8-sig")
        q("end").click()
        expect(loc(".qs-host")).not_to_contain_text("本人实际出行")
        loc("#primary-project-select").select_option("对照项目")
        expect(loc("#qa-list")).to_be_visible()
        select_panel(page, "exchange")
        q("import").click()
        field("source").set_input_files(folder / "sample.qdpx")
        q("preview").click()
        expect(loc("dialog[open]").last).to_contain_text("2 条选文")
        shot("import")
        q("commit").click()
        expect(loc(".qs-history")).to_contain_text("2 条选文")
        assert not requests
    print(
        "PASS: real exchange files, offline seats, draft recovery, blind release, human adoption and scoped comparison at four widths"
    )


if __name__ == "__main__":
    main(exercise)
