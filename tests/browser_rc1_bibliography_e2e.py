"""Exercise batch and manual decisions for a continued article."""

import json

from playwright.sync_api import expect

from tests.browser_research_e2e import main
from tests.test_rc1_bibliography_pages import DOI, NAME, no_folios


def exercise(page, engine, base, requests):
    loc = page.locator
    folder = "01_核心理论"
    path = engine.config.theory_dir / folder / NAME
    no_folios(path)
    assert not engine.sync_theory().errors
    before = path.read_bytes()
    page.goto(base, wait_until="domcontentloaded")
    loc(f'.tree-item[data-kb="theory"][data-sub="{folder}"]').click()
    loc("#btn-bibliography").click()
    expect(loc(".bib-doc")).to_have_count(1)
    with page.expect_file_chooser() as event:
        loc("#bib-pick").click()
    event.value.set_files(
        dict(
            name="独立书目.json",
            mimeType="application/json",
            buffer=json.dumps([{"DOI": DOI, "page": "15-32+68", "volume": 9}]).encode(),
        )
    )
    expect(loc("#bib-source")).to_contain_text("独立书目.json")
    loc(f'#bib-list button[title="{folder}/{NAME}"]').click()
    field = loc('[data-field="journal_page_range"]')
    expect(field).to_contain_text("不连续刊页不参与批选")
    expect(field).not_to_contain_text("有冲突")
    loc("#bib-all").check()
    loc("#bib-safe").click()
    expect(field.locator("select")).to_have_value("")
    expect(loc('[data-field="volume"] select')).to_have_value("safe")
    loc("#bib-preview").click()
    expect(loc(".bib-secondary")).to_be_visible()
    expect(loc(".bib-secondary")).not_to_contain_text("15-32+68")
    page.keyboard.press("Escape")
    field.locator("select").select_option("external")
    loc("#bib-preview").click()
    expect(loc(".bib-secondary")).to_contain_text("15-32+68")
    loc(".bib-secondary .btn-primary").click()
    expect(loc("#bib-message")).to_contain_text("已保存")
    expect(field).to_contain_text("已核")
    loc("#bib-undo").click()
    loc(".action-dialog [value=ok]").click()
    expect(loc("#bib-message")).to_contain_text("已撤销")
    assert path.read_bytes() == before and not requests
    print("PASS: discontinuous pages require a separate decision even without conflicts")


if __name__ == "__main__":
    main(exercise)
