"""Exercise manuscript delivery, re-reading and per-decision grants in a disposable Studio."""

import io
import json
import os
import secrets
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from playwright.sync_api import expect

from paper_rag.research import manuscript
from tests.browser_menus import evidence_action, turn_action
from tests.browser_research_e2e import main
from tests.test_v27_anchors import word_bytes

TITLE = "工具外借范围"
CLAIM = "只有南点试借过工具。"
NOTE = "南点借用簿第七页、北点值班记录第二页。"
SUMMARY = "试借不等于固定服务，保留地点限制。"
CONDITION = "如北点补交借用簿，重新核对。"
OTHER = "北点的回访时间另议。"
PRIVATE = "本机理由甲乙丙"
QUOTES = ("周三借出了一把钳子。", "北点从未开办外借。")


def layout(page, name, width, height):
    page.set_viewport_size({"width": width, "height": height})
    overflow = page.evaluate("""() => [...document.querySelectorAll(
        '.ev-dialog[open], .ev-dialog[open] .ev-dialog-body, .paper-research .paper-tools, ' +
        '.paper-research footer, #pl-choice, #pl-place, #pl-ref, .pl-refs, .pl-share'
    )].filter(e => e.clientWidth && e.scrollWidth > e.clientWidth + 1).map(e => e.id || e.className)""")
    assert not overflow, (name, width, overflow)
    expect(page.locator(".ev-dialog[open]").last.locator("footer button").last).to_be_in_viewport()
    if folder := os.getenv("RESEARCH_SHOTS"):
        page.screenshot(path=str(Path(folder) / f"links-{name}-{width}.png"), animations="disabled")


def prepare(page, engine, base):
    root = engine.config.primary_dir / "default"
    for site, quote in zip("南北", QUOTES, strict=True):
        (root / f"{site}点.txt").write_text(
            f"说话人 1 00:01:01\n借过工具吗？\n说话人 2 00:01:05\n{quote}", "utf8"
        )
    assert not engine.sync_primary().errors
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator
    expect(loc('#primary-project-select option[value="default"]')).to_have_count(1)
    loc("#nav-cleaning").click()
    for site, quote in zip("南北", QUOTES, strict=True):
        loc(f'#review-files [data-file="{site}点.txt"]').click()
        turn_action(loc(".rv-turn").filter(has_text=quote), "excerpt")
        expect(loc("#ev-text")).to_have_value(quote)
        loc("#ev-all").click()
        loc("#ev-save").click()
        expect(loc("#ev-save")).to_have_count(0)
    loc("#nav-evidence").click()
    expect(loc("#ev-message")).to_contain_text("2 份资料 · 2 条摘录")
    evidence_action(page, "research")
    loc("#paper-name").fill("合成工具借用研究")
    loc("#paper-works").fill("正文\n简报")
    loc("#paper-create").click()
    expect(loc("#paper-book")).to_contain_text("合成工具借用研究")
    for title, statement, summary in [(TITLE, CLAIM, SUMMARY), ("北点回访", "北点尚需回访。", OTHER)]:
        loc("#paper-compose > summary").click()
        loc("#paper-title").fill(title)
        loc("#paper-statement").fill(statement)
        for quote, role in zip(QUOTES, ("支持", "限定"), strict=True):
            key = loc("#paper-pick option").filter(has_text=quote).get_attribute("value")
            loc("#paper-pick").select_option(key)
            loc("#paper-role").select_option(role)
            loc("#paper-add").click()
        loc("#paper-propose").click()
        row = loc(".paper-list article").filter(has_text=title)
        expect(row).to_contain_text("待核对")
        row.locator('[id^="paper-review-"] > summary').click()
        row.locator('[id^="paper-reason-"]').fill(PRIVATE)
        row.locator('[id^="paper-accepted"]').click()
        expect(row).to_contain_text("已确认")
        row.locator(".pl-note summary").click()
        row.locator('[id^="paper-why-"]').fill(summary)
        if title == TITLE:
            row.locator('[id^="paper-condition-"]').fill(CONDITION)
        row.locator('[id^="paper-note-save-"]').click()
        expect(row.locator(".pl-note summary")).to_contain_text("已留存")


def download(page):
    with page.expect_download() as event:
        page.locator("#pl-commit").click()
    expect(page.locator("#paper-message")).to_contain_text("已生成 Word 稿")
    assert event.value.suggested_filename.endswith(".docx")
    raw = event.value.path().read_bytes()
    with ZipFile(io.BytesIO(raw)) as package:
        parts = b"\n".join(package.read(name) for name in package.namelist())
        assert all(x.encode() not in parts for x in (PRIVATE, SUMMARY, CONDITION, OTHER, *QUOTES))
    result = manuscript.parse(raw, ".docx")
    assert not result["orphan_notes"]
    return raw, result["paragraphs"]


def export(page):
    loc = page.locator
    loc("#paper-word").click()
    plain = "服务范围尚待核实。"
    loc("#pl-text").fill(plain)
    loc("#pl-preview").click()
    expect(loc("#pl-count")).to_have_text("1 段 · 0 处注释")
    expect(loc(".pl-paragraph")).to_have_text(plain)
    _, rows = download(page)
    assert len(rows) == 1 and rows[0]["text"] == plain and not rows[0]["notes"]
    for kind, label in (("footnote", "脚注"), ("endnote", "尾注")):
        loc("#paper-word").click()
        loc("#pl-title").fill("外借情况")
        loc("#pl-kind").select_option(kind)
        loc("#pl-text").fill(f"| 地点 | 发现 |\n| --- | --- |\n| 南点 | {CLAIM} |")
        loc("#pl-text").press("Control+End")
        loc("#pl-text").press("ArrowLeft")
        loc("#pl-text").press("ArrowLeft")
        loc("#pl-writing summary").click()
        loc("#pl-note").fill(NOTE)
        loc("#pl-add").click()
        assert CLAIM + "[^1]" in loc("#pl-text").input_value()
        loc("#pl-preview").click()
        expect(loc("#pl-count")).to_have_text("5 段 · 1 处注释")
        expect(loc(".pl-paragraph")).to_have_text(CLAIM)
        expect(loc("#pl-place")).to_contain_text(label + " 1")
        expect(loc("#pl-place")).to_contain_text(NOTE)
        loc("#pl-all summary").click()
        expect(loc("#pl-all-text")).to_contain_text("外借情况")
        expect(loc("#pl-all-text")).to_contain_text(NOTE)
        loc("#pl-all summary").click()
        if kind == "footnote":
            loc("#pl-entry").select_option(label="北点回访")
            expect(loc("#pl-ref")).to_contain_text("北点尚需回访。")
            loc("#pl-entry").select_option(label="建议核对 · " + TITLE)
            expect(loc("#pl-exact")).to_have_value(CLAIM)
            expect(loc(".pl-refs :checked")).to_have_count(2)
            # Both excerpts have identical line numbers and timestamps.
            for site, quote in zip("南北", QUOTES, strict=True):
                ref = loc(".pl-refs label").filter(has_text=quote)
                expect(ref).to_contain_text(f"{site}点.txt")
                expect(ref).to_contain_text("00:01:05")
            loc("#pl-link").click()
            expect(loc("#pl-links")).to_contain_text(TITLE + "（2 处）")
            expect(loc(".pl-association")).to_have_count(0)
            loc("#pl-place").evaluate("e => e.scrollIntoView({block:'center'})")
            layout(page, "preview", 1360, 960)
            for selector in (".pl-paragraph", "#pl-place .paper-hint", ".pl-refs", "#pl-commit"):
                expect(loc(selector)).to_be_in_viewport()
            layout(page, "preview", 520, 660)
        raw, rows = download(page)
        (table,) = Document(io.BytesIO(raw)).tables
        assert [[c.text for c in r.cells] for r in table.rows] == [["地点", "发现"], ["南点", CLAIM]]
        assert rows[-1]["table"] and rows[-1]["text"] == CLAIM
        (note,) = rows[-1]["notes"]
        assert (note["kind"], note["offset"], note["content"]) == (kind, len(CLAIM), NOTE)
        expect(loc(".pl-association")).to_have_count(1)
        expect(loc(".pl-association")).to_contain_text("依据 1、2")
        if kind == "footnote":
            bindings = audit(page, raw, "正文")
            expect(bindings).to_contain_text("已定位")
            expect(bindings).to_contain_text("表格")
            expect(bindings).to_contain_text("1 支持、2 限定")


def docx_upload(raw):
    return {
        "name": "外借简报.docx",
        "buffer": raw,
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }


def audit(page, raw, work):
    loc = page.locator
    if not loc("#paper-audit").evaluate("e => e.open"):
        loc("#paper-audit > summary").click()
    loc("#paper-work").select_option(work)
    loc("#paper-file").set_input_files(docx_upload(raw))
    loc("#paper-compare").click()
    expect(loc("#paper-bindings")).to_be_visible()
    expect(loc("#paper-result")).to_contain_text("1 条已采纳判断未登记此稿位置")
    return loc("#paper-bindings article")


def existing(page):
    loc = page.locator
    middle = [f"走访记录第 {n} 项。" for n in range(1, 25)]
    raw = word_bytes(CLAIM + "[^8]", *middle, CLAIM, definitions={8: NOTE})
    loc("#paper-word").click()
    loc("#pl-mode").select_option("link")
    loc("#pl-work").select_option("简报")
    loc("#pl-file").set_input_files(docx_upload(raw))
    loc("#pl-preview").click()
    expect(loc("#pl-count")).to_have_text("26 段 · 1 处注释")
    expect(loc("#pl-select option")).to_have_count(2)
    loc("#pl-filter").select_option("notes")
    expect(loc("#pl-select option")).to_have_count(1)
    loc("#pl-filter").select_option("suggested")
    loc("#pl-search").fill("26")
    expect(loc("#pl-select")).to_have_value("26")
    loc("#pl-search").fill("")
    for _ in range(3):
        loc("#pl-next").click()
        expect(loc("#pl-note-choice option")).to_have_count(1)
        loc("#pl-prev").click()
        expect(loc("#pl-place")).to_contain_text("脚注 8")
    loc(".pl-refs input").last.uncheck()
    loc("#pl-link").click()
    loc("#pl-next").click()
    loc(".pl-refs input").first.uncheck()
    loc("#pl-link").click()
    expect(loc(".pl-link")).to_have_count(2)
    layout(page, "existing", 850, 760)
    with page.expect_response("**/api/evidence/research/paper-confirm") as response:
        loc("#pl-commit").click()
    sent = response.value.request.post_data_json["selections"]
    assert [(s["paragraph"], s["numbers"]) for s in sent] == [(1, [1]), (26, [2])]
    assert sent[0]["note"] == {"id": "8", "kind": "footnote"} and sent[1]["note"] is None
    assert "docx" not in response.value.json()
    expect(loc("#paper-message")).to_contain_text("已保存 2 处关联")
    bindings = audit(page, raw, "简报")
    expect(bindings).to_have_count(2)
    for i, text in enumerate(("1 支持", "2 限定")):
        expect(bindings.nth(i)).to_contain_text("已定位")
        expect(bindings.nth(i)).to_contain_text(text)
    for _ in range(3):
        loc("#paper-later").click()
        expect(loc("#paper-passages article")).to_have_count(2)
        loc("#paper-earlier").click()
        expect(loc("#paper-passages")).to_contain_text(NOTE)
    # A revised Word file repeats the claim but has lost its distinguishing note.
    revised = word_bytes(CLAIM, *middle, CLAIM, definitions={})
    bindings = audit(page, revised, "简报")
    expect(bindings.locator("strong")).to_have_text([TITLE + " · 多处可能对应"] * 2)
    expect(bindings.locator(".ev-warn")).to_have_count(2)
    loc("#paper-bindings").evaluate("e => e.scrollIntoView({block:'center'})")
    layout(page, "ambiguous", 850, 760)
    loc("#paper-binding-1").click()
    expect(loc(".paper-list article").filter(has_text=TITLE)).to_be_focused()


def handoff(page):
    loc = page.locator
    dialog = loc('dialog[aria-label="导出交接摘要"]')
    main_text = dialog.get_by_label("交接摘要", exact=True)
    for include in (False, True):
        loc("#paper-export").click()
        expect(dialog.locator("[data-export-note]")).to_have_count(2)
        expect(dialog.locator("[data-export-note]:checked")).to_have_count(0)
        original = main_text.input_value()
        assert CLAIM in original and all(x not in original for x in (PRIVATE, SUMMARY, CONDITION, OTHER))
        if include:
            revised = original + "\n下次核对原始登记。"
            main_text.fill(revised)
            choice = dialog.locator("label").filter(has_text=TITLE).locator("[data-export-note]")
            if not choice.is_visible():
                dialog.locator("details > summary").click()
            choice.check()
            expect(loc("#paper-note-preview")).to_contain_text(SUMMARY)
            expect(loc("#paper-note-preview")).to_contain_text(CONDITION)
            expect(main_text).to_have_value(revised)
            layout(page, "handoff", 850, 760)
        with page.expect_download() as event:
            loc("#paper-save").click()
        result = event.value.path().read_text(encoding="utf8")
        assert all(x not in result for x in (PRIVATE, OTHER, *QUOTES))
        if include:
            assert result.startswith(revised) and SUMMARY in result and CONDITION in result
        else:
            assert result == original
        expect(dialog).to_have_count(0)


def sharing(page, base):
    loc = page.locator
    token = secrets.token_hex(32)

    def read(**args):
        response = page.request.post(
            base + "/api/evidence/research/bridge",
            data={
                "tool": "get_research_brief",
                "project": "default",
                "session": token,
                "readonly": True,
                "args": args,
            },
        )
        assert response.ok, response.status
        return response.json()

    pending = read()
    assert not pending["authorized"]
    loc("#paper-refresh").click()
    expect(loc("#paper-connection")).to_have_value(pending["connection"])
    expect(loc("#paper-submit")).to_be_disabled()
    expect(loc("#paper-share")).not_to_be_checked()
    loc("#paper-access summary").filter(has_text="本次分享学术取舍").click()
    expect(loc("[data-grant-note]")).to_have_count(2)
    expect(loc("[data-grant-note]:checked")).to_have_count(0)
    chosen = loc(".pl-share label").filter(has_text=SUMMARY).locator("input")
    chosen.check()
    key = chosen.input_value()
    layout(page, "sharing", 520, 660)
    with page.expect_response("**/api/evidence/research/grant") as response:
        loc("#paper-grant").click()
    assert response.value.request.post_data_json["share_decisions"] == [key]
    expect(loc("#paper-message")).to_contain_text("已授权")
    brief = read(max_bytes=60000)
    assert brief["notebook"]["id"] == loc("#paper-book").input_value()
    assert not brief["can_submit"] and not brief["manuscript_version"]
    assert len(brief["entries"]) == 2
    (shared,) = [e for e in brief["entries"] if "shared_decision" in e]
    assert shared["title"] == TITLE and shared["shared_decision"]["summary"] == SUMMARY
    assert shared["shared_decision"]["condition"] == CONDITION
    details = [read(view="detail", entry_id=e["id"]) for e in brief["entries"]]
    assert all(secret not in str([brief, details]) for secret in (PRIVATE, OTHER, NOTE, *QUOTES))
    assert SUMMARY in str(details)
    row = loc(".paper-list article").filter(has_text=TITLE)
    row.locator(".pl-note summary").click()
    row.locator('[id^="paper-note-remove-"]').click()
    loc('.action-dialog button[value="ok"]').click()
    expect(loc("#paper-message")).to_contain_text("已删除交接说明")
    expect(row).to_contain_text("已确认")
    expect(row).to_contain_text(PRIVATE)
    expect(loc(".pl-note summary").filter(has_text="已留存")).to_have_count(1)
    after = read()
    assert after["notebook"]["id"] == brief["notebook"]["id"]
    assert all("shared_decision" not in e for e in after["entries"])
    detail = read(view="detail", entry_id=shared["id"])
    assert detail["parts"] and all(
        x not in str([after, detail]) for x in (SUMMARY, CONDITION, OTHER, PRIVATE)
    )
    loc("#paper-access > summary").click()
    loc("#paper-stop").click()
    expect(loc("#paper-message")).to_contain_text("已停止")
    assert not read(view="detail", entry_id=shared["id"])["authorized"]


def notebook_pages(page):
    loc = page.locator
    loc("#paper-import > summary").click()
    records = [
        {"kind": "checkpoint", "title": f"线索第 {n} 项", "statement": f"补核第 {n} 张清单。"}
        for n in range(37)
    ]
    loc("#paper-files").set_input_files(
        {"name": "线索.json", "mimeType": "application/json", "buffer": json.dumps(records).encode()}
    )
    loc("#paper-preview").click()
    loc("#paper-select-new").click()
    loc("#paper-commit").click()
    expect(loc("#paper-slice")).to_have_text("1–36 / 39")
    titles = loc(".paper-list article > strong")
    first = titles.all_text_contents()
    assert len(first) == 36
    for _ in range(3):
        loc("#paper-forward-page").click()
        expect(loc("#paper-slice")).to_have_text("37–39 / 39")
        assert len(set(first + titles.all_text_contents())) == 39
        loc("#paper-back-page").click()
        expect(titles).to_have_text(first)
    loc("#paper-find-record").fill(TITLE)
    expect(titles).to_have_text([TITLE])
    expect(loc(".pl-association")).to_have_count(3)
    layout(page, "records", 520, 660)


def exercise(page, engine, base, requests):
    prepare(page, engine, base)
    export(page)
    existing(page)
    handoff(page)
    sharing(page, base)
    notebook_pages(page)
    page.locator("#paper-close").click()
    assert not requests
    print(
        "PASS: DOCX downloads and re-read, multi-source links, repeated text, Markdown, selective grants, revocation and paging"
    )


if __name__ == "__main__":
    main(exercise)
