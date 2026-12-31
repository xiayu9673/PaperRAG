"""An isolated synthetic PDF. Inspect both directions and only copy checked source spans."""

from functools import partial
import os
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from tests import browser_research_e2e as harness
from tests.test_v27_scan_proof import NAME, SCAN, mixed, pdf, recognize


def exercise(page, engine, base, requests):
    loc = page.locator
    target = engine.config.theory_dir / NAME
    mixed(target)
    from tests.test_v27_table_review import grid
    cargo=engine.config.theory_dir / "cargo.pdf"
    grid(cargo)
    snapshot=cargo.read_bytes()
    from paper_rag.pdf_worker import pdf_task
    from tests.test_v27_table_coverage import _draw, mineral_groups
    import pymupdf

    @pdf_task
    def build_partial():
        with pymupdf.open() as doc:
            p=doc.new_page(width=440,height=470)
            _draw(p,70,"表2 入站记录")
            _draw(p,280,"表3 出站记录","merge")
            doc.new_page(width=440,height=470).insert_text((40,40),"No grid on this page.")
            doc.save(engine.config.theory_dir / "two-tables.pdf")
    build_partial()
    from tests.test_v27_pdf_structure import proceedings, TITLES
    from tests.test_v27_complex_tables import _canopy, _locks
    proceedings(engine.config.theory_dir / "layout.pdf")

    @pdf_task
    def build_chain():
        with pymupdf.open() as doc:
            _locks(doc)
            _locks(doc, unit="", n=2)
            doc.save(engine.config.theory_dir / "locks.pdf")
        with pymupdf.open() as doc:
            _canopy(doc, heading="收集（千克）")
            doc.save(engine.config.theory_dir / "measures.pdf")
    build_chain()
    mineral_groups(engine.config.theory_dir / "groups.pdf", rotation=90)
    raw = target.read_bytes()
    story = engine.config.theory_dir / "跨页核对.pdf"
    pdf(story, "Records: rural", "water   supply", "fell by 5 kg.")
    assert not engine.sync_theory().errors
    page.add_init_script(
        "Object.defineProperty(navigator,'clipboard',{value:{writeText:t=>{window._lastQuote=t;return Promise.resolve()}}})"
    )
    page.goto(base, wait_until="domcontentloaded")

    def book(name):
        loc('#theory-tree [data-sub=""]').first.click()
        loc(f'tr[data-rel="{name}"]').click()
        expect(loc("#btn-scan-proof")).to_be_visible()

    def point(image, x, y):
        image.evaluate(
            """(img,[x,y])=>{
          const b=img.getBoundingClientRect(),scale=Math.min(b.width/img.naturalWidth,b.height/img.naturalHeight);
          img.dispatchEvent(new MouseEvent('click',{bubbles:true,
            clientX:b.left+b.width/2+(x-.5)*img.naturalWidth*scale,
            clientY:b.top+b.height/2+(y-.5)*img.naturalHeight*scale}));
        }""",
            [x, y],
        )

    def sel(field):
        return field.evaluate("t=>[t.selectionStart,t.value.slice(t.selectionStart,t.selectionEnd)]")

    def el(key):
        return loc(f'.sp-dialog [data-id="{key}"]')

    def check_width(name):
        for w, h in [(1360, 900), (940, 810), (850, 760), (640, 760)]:
            page.set_viewport_size(dict(width=w, height=h))
            page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))")
            assert page.evaluate("""()=>[...document.querySelectorAll('.sp-dialog,.sp-main,.sp-main section,.sp-dialog footer')]
                .every(e=>e.scrollWidth<=e.clientWidth+1&&e.getBoundingClientRect().bottom<=innerHeight+1)"""), (
                w
            )
            if name=="calc":
                expect(el("answer")).to_be_in_viewport(ratio=0.9)
            if folder := os.getenv("PROOF_SHOTS"):
                page.screenshot(path=str(Path(folder) / f"{name}-{w}.png"))
        page.set_viewport_size(dict(width=1200, height=800))

    book(NAME)
    loc("#btn-page-ocr").click()
    loc("#po-all").click()
    page.get_by_label("选择第 2 页", exact=True).check()
    loc("#po-recognize").click()
    expect(loc("#po-text")).to_have_value(SCAN)
    expect(loc("#po-image.sp-mapped img")).to_be_visible()
    point(loc("#po-image img"), 0.53, 0.60)
    assert sel(loc("#po-text")) == [SCAN.rindex("120"), "120"]
    loc("#po-text").evaluate("el=>el.setSelectionRange(9,12)")
    expect(loc("#po-image .sp-mark")).to_have_count(1)
    loc("#po-text").fill("手改草稿")
    expect(loc("#po-image .sp-mark")).to_have_count(0)
    loc("#po-text").fill(SCAN)
    # This book has only one scan. A successful save closes the panel.
    with page.expect_response(lambda r: r.url.endswith("/api/file/page-ocr") and
                              r.request.post_data_json.get("action") == "save") as saved:
        loc("#po-save").click()
    result = saved.value.json()
    assert result["remaining"] == 0 and result["saved"]["2"] == SCAN
    expect(loc(".page-ocr")).to_have_count(0)
    loc("#btn-scan-proof").click()
    expect(el("text")).to_have_value("Harvest 2025\nOutput (kg)")
    el("text").select_text()
    el("role").select_option(label="表头")
    el("add").click()
    el("next").click()
    expect(el("text")).to_have_value(SCAN)
    el("role").select_option(label="原文")
    point(loc(".sp-image img"), 0.53, 0.60)
    assert sel(el("text")) == [SCAN.rindex("120"), "120"]
    el("printed").fill("23")
    el("add").click()
    expect(el("parts")).to_contain_text("120")
    el("zoom").click()
    expect(loc(".sp-image.zoom .sp-mark")).to_have_count(1)
    el("zoom").click()
    check_width("values")
    el("confirm").click()
    expect(el("status")).to_contain_text("已保存")
    el("copy").click()
    page.wait_for_function("window._lastQuote?.includes('原书第 23 页')")
    assert "Output (kg)" in page.evaluate("window._lastQuote")
    page.keyboard.press("Escape")
    expect(loc(".sp-dialog")).to_have_count(0)
    page.reload(wait_until="domcontentloaded")
    book(NAME)
    loc("#btn-scan-proof").click()
    expect(el("saved")).to_be_visible()
    el("saved").select_option(index=1)
    expect(el("parts")).to_contain_text("120")
    el("revoke").click()
    loc("dialog.action-dialog [value=ok]").click()
    expect(el("status")).to_contain_text("已撤销")
    el("close").click()
    loc("#btn-drawer-close").click()
    book(story.name)
    loc("#btn-scan-proof").click()
    expect(el("text")).to_have_value("Records: rural")
    el("query").fill("rural water supply fell")
    loc(".sp-toolbar form button").click()
    expect(el("matches").locator("button")).to_have_count(3)
    for n, excerpt in enumerate(["rural", "water   supply", "fell"], 1):
        el("matches").locator("button").nth(n - 1).click()
        expect(el("page")).to_have_value(str(n))
        page.wait_for_function(
            "txt=>{let t=document.querySelector('.sp-main textarea');return t.value.slice(t.selectionStart,t.selectionEnd)===txt}",
            arg=excerpt,
        )
        el("add").click()
    check_width("cross")
    el("confirm").click()
    expect(el("status")).to_contain_text("已保存")
    el("copy").click()
    page.wait_for_function("window._lastQuote?.includes('PDF 第 3 页')")
    assert page.evaluate("window._lastQuote").count("PDF 第") == 3
    el("close").click()
    loc("#btn-drawer-close").click()
    book(cargo.name)
    loc("#btn-scan-proof").click()
    el("tables").click()
    expect(el("range")).to_contain_text("24 / 24")
    expect(el("grid")).to_be_visible()
    expect(el("confirm")).to_be_hidden()
    choices = el("cells").locator("[data-add]")
    choices.nth(0).click()
    expect(loc(".sp-image .sp-mark")).to_have_count(3)
    el("context").get_by_text("表题与单位").click()
    expect(el("status")).to_contain_text("适用范围")
    expect(loc(".sp-image .sp-mark").first).to_be_visible()
    el("context").get_by_text("返回原位置").click()
    el("context").get_by_text("查看表注").click()
    expect(el("status")).to_contain_text("注释")
    expect(loc(".sp-image .sp-mark")).to_have_count(1)
    el("context").get_by_text("返回原位置").click()
    expect(loc(".sp-image .sp-mark")).to_have_count(3)
    choices.nth(1).click()
    el("direction").select_option(label="下降")
    el("calc").click()
    expect(el("answer")).to_contain_text("与文中方向不符")
    check_width("calc")
    page.set_viewport_size(dict(width=640,height=760))
    el("calc").click()
    expect(el("answer")).to_contain_text("与文中方向不符")
    expect(el("answer")).to_be_in_viewport(ratio=0.9)
    page.set_viewport_size(dict(width=1200,height=800))
    # Wait until the viewport and image have both returned from mobile mode.
    page.wait_for_function("""() => {
      const img=document.querySelector('.sp-image img'), mark=document.querySelector('.sp-image .sp-mark');
      return innerWidth===1200 && mark && mark.getBoundingClientRect().width>0 &&
        img.getBoundingClientRect().width>300;
    }""")
    first_box = loc(".sp-image .sp-mark").first.bounding_box()
    assert first_box
    page.mouse.click(first_box["x"]+first_box["width"]/2,first_box["y"]+first_box["height"]/2)
    expect(el("cells").locator("[data-cell][aria-pressed=true]")).to_contain_text("13.10")
    el("clear").click()
    expect(el("answer")).to_be_empty()
    choices.nth(0).click()
    choices.nth(8).click()
    expect(el("page")).to_have_value("2")
    expect(loc(".sp-image .sp-mark")).to_have_count(3)
    el("op").select_option("sum")
    el("calc").click()
    expect(el("answer")).to_contain_text("24.00 吨")
    choices.nth(16).click()
    expect(el("page")).to_have_value("3")
    expect(el("status")).to_contain_text("续表关系未确认")
    el("calc").click()
    expect(el("status")).to_contain_text("跨表")
    expect(el("answer")).to_be_empty()
    el("terms").fill("东段 2024")
    el("terms").press("Enter")
    expect(el("range")).to_contain_text("第 3–3 页")
    expect(el("cells").locator("[data-cell]").first).to_contain_text("东段")
    expect(el("selected")).to_be_empty()
    el("tables").click()
    expect(el("text")).to_be_visible()
    expect(el("parts")).to_be_empty()
    expect(el("confirm")).to_be_disabled()
    el("close").click()
    assert cargo.read_bytes()==snapshot
    loc("#btn-drawer-close").click()
    book("two-tables.pdf")
    loc("#btn-scan-proof").click()
    el("tables").click()
    expect(el("range")).to_contain_text("10 / 10")
    expect(el("regions")).to_contain_text("待核")
    choices.first.click()
    el("regions").click()
    expect(el("cells")).to_be_hidden()
    merged=el("gaps").locator("[data-region]").filter(has_text="合并数据格")
    expect(merged).to_have_count(1)
    merged.click()
    expect(el("status")).to_contain_text("虚线区域")
    expect(loc(".sp-review-region .sp-mark")).to_have_count(1)
    # ResizeObserver can replace a mark between locating it and reading its style.
    expect(loc(".sp-review-region .sp-mark")).to_have_css("outline-style", "dashed")
    check_width("regions")
    el("gaps").locator("[data-region]").filter(has_text="第 2 页").first.click()
    expect(el("page")).to_have_value("2")
    expect(el("status")).to_contain_text("只能定位到页")
    expect(loc(".sp-mark")).to_have_count(0)
    el("regions").click()
    expect(choices.first).to_have_attribute("aria-pressed","true")
    expect(el("cells")).not_to_contain_text("718")
    el("terms").fill("原表")
    el("terms").press("Enter")
    expect(el("range")).to_contain_text("第 2–2 页")
    expect(el("selected")).to_be_empty()
    el("regions").click()
    expect(el("gaps")).not_to_contain_text("第 1 页")
    el("tables").click()
    expect(el("confirm")).to_be_disabled()
    page.keyboard.press("Escape")
    expect(loc(".sp-dialog")).to_have_count(0)
    loc("#btn-drawer-close").click()
    book("groups.pdf")
    loc("#btn-scan-proof").click()
    el("tables").click()
    expect(el("range")).to_contain_text("8 / 8")
    expect(el("regions")).to_be_hidden()
    group=el("cells").locator('[role="listitem"]')
    expect(group.first).to_contain_text("西矿 / 花岗岩")
    expect(group.nth(4)).to_contain_text("南矿 / 花岗岩")
    group.first.locator("[data-add]").click()
    expect(loc(".sp-image .sp-mark")).to_have_count(4)
    group.nth(2).locator("[data-add]").click()
    el("op").select_option("sum")
    el("calc").click()
    expect(el("answer")).to_contain_text("21.0 千克")
    check_width("groups")
    el("close").click()
    loc("#btn-drawer-close").click()
    book("locks.pdf")
    loc("#btn-scan-proof").click()
    el("tables").click()
    el("cells").locator("[data-add]").nth(4).click()
    expect(el("page")).to_have_value("2")
    el("context").get_by_text("对照前页").click()
    expect(el("page")).to_have_value("1")
    expect(el("status")).to_contain_text("还未确认")
    expect(loc(".sp-image .sp-mark")).to_have_count(1)
    el("context").get_by_text("返回原位置").click()
    expect(el("page")).to_have_value("2")
    expect(el("selected").locator("button")).to_have_count(1)
    el("close").click()
    loc("#btn-drawer-close").click()

    book("measures.pdf")
    loc("#btn-scan-proof").click()
    el("tables").click()
    el("cells").locator("[data-add]").first.click()
    el("context").get_by_text("核对单位").click()
    expect(el("status")).to_contain_text("千克")
    expect(el("status")).to_contain_text("毫升")
    expect(loc(".sp-image .sp-mark")).to_have_count(2)
    if folder := os.getenv("PROOF_SHOTS"):
        page.screenshot(path=str(Path(folder) / "measures.png"))
    el("context").get_by_text("返回原位置").click()
    el("cells").locator("[data-add]").nth(2).click()
    el("calc").click()
    expect(el("status")).to_contain_text("单位或分母不明")
    expect(el("answer")).to_be_empty()
    el("close").click()
    loc("#btn-drawer-close").click()

    book("layout.pdf")
    loc('[data-pr-action="enter-fs"]').click()
    expect(loc(".pr-page-input")).to_have_value("1")
    toggle = loc('[data-pr-action="outline"]')
    toggle.click()
    toc = loc(".pr-reader .pr-toc-item")
    expect(toc).to_have_count(len(TITLES))
    expect(toc.nth(2)).to_contain_text("1–2")
    expect(toc.nth(2)).to_contain_text(TITLES[2])
    if folder := os.getenv("PROOF_SHOTS"):
        page.screenshot(path=str(Path(folder) / "layout.png"))
    for n, p, pos in [(2,1,.90),(5,2,.66),(4,2,.41)]:
        if toggle.get_attribute("aria-pressed") == "false":
            toggle.click()
        toc.nth(n).click()
        expect(loc(".pr-page-input")).to_have_value(str(p))
        page.wait_for_function("""([p, pos]) => {
          const stage = document.querySelector(".pr-stage").getBoundingClientRect();
          const box = document.querySelectorAll(".pr-page-slot")[p-1].getBoundingClientRect();
          return Math.abs(box.top+box.height*pos-stage.top)<55;
        }""", arg=[p,pos], timeout=4000)
        if n==5:
            page.set_viewport_size(dict(width=850,height=780))
    assert not requests and target.read_bytes() == raw
    print(
        "PASS: OCR area ↔ exact text, edited fallback, duplicate 120, saved header and printed page, reopen, revoke, three-page quote, select and check table cells"
    )


if __name__ == "__main__":
    with patch.object(
        harness, "create_app", side_effect=partial(harness.create_app, local_ocr_override=recognize)
    ):
        harness.main(exercise)
