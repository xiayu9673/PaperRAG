"""Exercise the visible page picker, editing, durable decisions and original-page retrieval."""
import os
from functools import partial
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from tests import browser_research_e2e as harness
from tests.test_page_ocr import API, NAME, OCR, FINAL, mixed


def exercise(page, engine, base, requests):
    loc = page.locator
    pdf = engine.config.theory_dir / NAME
    mixed(pdf)
    original = pdf.read_bytes()
    assert not engine.sync_theory().errors
    operations = []
    external = []

    def log(req):
        if req.method == "POST" and not req.url.startswith(base + "/"):
            external.append(req.url)
        if req.url == base + API:
            operations.append(req.post_data_json)

    def open_book():
        loc('#theory-tree [data-sub=""]').first.click()
        loc(f'tr[data-rel="{NAME}"]').click()
        loc("#btn-page-ocr").click()
        expect(loc("#po-count")).to_contain_text("/ 3")
        expect(loc("#po-image img")).to_be_visible()

    def confirm():
        loc("dialog.action-dialog [value=ok]").click()

    def width(name):
        for w,h in ((1360,900),(1024,820),(940,820),(850,760)):
            page.set_viewport_size(dict(width=w,height=h))
            assert page.evaluate("""()=>[...document.querySelectorAll('.page-ocr,#po-body,#po-list,.po-index,.page-ocr footer,#po-review')]
                .every(e=>!e.clientWidth||(e.scrollWidth<=e.clientWidth+1&&e.getBoundingClientRect().bottom<=innerHeight+1))"""),w
            if path:=os.getenv('PAGE_SHOTS'):
                page.screenshot(path=str(Path(path)/f'{name}-{w}.png'))

    page.on("request", log)
    page.goto(base, wait_until="domcontentloaded")
    open_book()
    page.wait_for_function("document.querySelectorAll('.po-thumb img').length===3")
    expect(loc(".po-row button")).to_have_count(3)
    expect(loc("#po-save")).to_be_enabled()
    expect(loc("#po-save")).to_contain_text("确认补扫并入库 3 页")
    loc("#po-all").click()
    expect(loc("#po-recognize")).to_be_disabled()
    expect(loc("#po-save")).to_be_disabled()
    width("select")
    page.get_by_label("选择第 2 页", exact=True).check()
    loc("#po-recognize").click()
    expect(loc("#po-text")).to_have_value("2025\n"+OCR)
    expect(loc("#po-advice")).to_contain_text("第 1 行")
    expect(loc("#po-advice")).to_contain_text("不同位置")
    expect(loc("#po-existing")).to_contain_text("2025")
    loc("#po-text").fill(FINAL)
    expect(loc("#po-advice")).not_to_contain_text("第 1 行")
    width("review")
    page.keyboard.press("Escape")
    loc("dialog.action-dialog [value=cancel]").click()
    expect(loc("#po-text")).to_have_value(FINAL)
    loc("#po-save").click()
    expect(loc("#po-message")).to_contain_text("已补入 1 页")
    assert [x["page"] for x in operations if x["action"]=="ocr"] == [2]
    loc("#po-all").click()
    loc("#po-ignore").click()
    expect(loc("#po-count")).to_contain_text("待处理 0")
    loc('#po-list [data-page="3"]').click()
    loc("#po-undo").click()
    expect(loc("#po-count")).to_contain_text("待处理 1")
    loc("#po-all").click()
    loc("#po-ignore").click()
    expect(loc("#po-count")).to_contain_text("待处理 0")
    loc("#po-done").click()
    expect(loc("#drawer-warning")).to_be_hidden()
    page.reload(wait_until="domcontentloaded")
    open_book()
    expect(loc("#po-count")).to_contain_text("待处理 0")
    loc('#po-list [data-page="2"]').click()
    expect(loc("#po-text")).to_have_value(FINAL)
    page.keyboard.press("Escape")
    expect(loc("#btn-page-ocr")).to_be_focused()
    page.keyboard.press("Escape")
    loc("#nav-search").click()
    loc('#search-kb-toggle [data-kb=theory]').click()
    loc("#search-exact").fill(FINAL)
    loc("#btn-run-search").click()
    expect(loc(".hit-card")).to_have_count(1)
    loc(".hit-card").get_by_text("查看原文",exact=True).click()
    expect(loc(".matched-passage")).to_contain_text(FINAL)
    page.wait_for_function("PaperReader.getReadingState().ready && PaperReader.getCurrentPage()===2")
    assert not requests and not external and pdf.read_bytes()==original
    print("PASS: page selection, preview, offline draft, correction, ignore, restore, reload, exact PDF page")


if __name__ == "__main__":
    with patch.object(harness, "create_app", side_effect=partial(
            harness.create_app, local_ocr_override=lambda imgs: ["2025\n"+OCR]*len(imgs))):
        harness.main(exercise)
