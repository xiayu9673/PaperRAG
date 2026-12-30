"""User-facing reader regression. Only synthetic local material, real PDF.js and browser layout."""
import re

import pymupdf
from docx import Document
from playwright.sync_api import expect

from tests.browser_research_e2e import main


def check_sidebars(page, outline):
    """Drive the shipped reader, including its interaction with note editing."""
    inspector = page.locator(".drawer-inspector")
    page.keyboard.press("ArrowLeft")
    expect(outline).to_be_visible()
    expect(inspector).to_be_hidden()
    page.keyboard.press("ArrowRight")
    expect(outline).to_be_hidden()
    expect(inspector).to_be_visible()
    note = page.locator("#ann-reading-note")
    note.focus()
    page.keyboard.press("ArrowRight")
    expect(inspector).to_be_visible()
    expect(note).to_be_focused()
    note.blur()
    page.keyboard.press("ArrowRight")
    expect(inspector).to_be_hidden()


def check_pdf_keys(page):
    loc = page.locator
    loc('#theory-tree [data-sub=""]').first.click()
    row = loc('#file-table-body tr[data-rel="分页.pdf"]')
    expect(row).to_be_visible()
    # Long names must remain reachable without pushing the whole page off screen.
    for width in (850, 1280):
        page.set_viewport_size({"width": width, "height": 820})
        expect(loc("#file-table-body").get_by_text("长文件名" * 12, exact=False).first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    row.click()
    loc('[data-pr-action="enter-fs"]').click()
    number = loc(".pr-page-input")
    expect(number).to_have_value("1")
    check_sidebars(page, loc(".pr-reader .pr-outline-pane"))
    expect(number).to_have_value("1")
    # A page key on a form control must not navigate the document.
    for field in (number, loc(".pr-zoom-select")):
        assert field.evaluate("""el => {
            el.focus();
            return el.dispatchEvent(new KeyboardEvent('keydown',
                {key:'ArrowDown', bubbles:true, cancelable:true}));
        }""")
        field.blur()
    for key, target in (("ArrowDown", 2), ("ArrowUp", 1), ("PageDown", 2), ("PageUp", 1)):
        page.keyboard.press(key)
        expect(number).to_have_value(str(target))
        page.wait_for_function("""n => {
            const stage = document.querySelector('.pr-stage');
            const slot = stage.querySelectorAll('.pr-page-slot')[n - 1];
            const mid = stage.getBoundingClientRect().top + stage.clientHeight / 2;
            return slot && slot.getBoundingClientRect().top <= mid && slot.getBoundingClientRect().bottom >= mid;
        }""", arg=target)
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(loc("#doc-drawer")).to_be_hidden()


def exercise(page, engine, base, requests):
    root = engine.config.theory_dir
    (root / ("长文件名" * 12 + ".txt")).write_text("排版检查", encoding="utf8")
    word = Document()
    line = "这是访谈中需要反复核对的一段原话，核对后仍需保留上下文。" * 5
    for n in range(250):
        word.add_paragraph(f"第{n}次访谈。{line}")
    word.save(root / "核对.docx")
    long_text = "\n\n".join(f"第{n}次访谈。{line}" for n in range(1300))
    (root / "手记.md").write_text(long_text, encoding="utf8")
    with pymupdf.open() as pdf:
        for _ in range(4):
            pdf.new_page()
        pdf.save(root / "扫描件.pdf")
        pdf.set_toc([[1, "第一页", 1], [1, "第二页", 2]])
        pdf.save(root / "分页.pdf")
    (root / "扫描件.ocr.md").write_text("## [PDF p.1]\n\n" + long_text, encoding="utf8")

    def clock(t):
        return f"{t//3600:02}:{t//60%60:02}:{t%60:02},000"

    subtitles = "".join(f"{i+1}\n{clock(i*10)} --> {clock(i*10+8)}\n说话人 1："
                        f"第{i}段。{'𠮷' * 8}{line}{line}\n\n" for i in range(900))
    (root / "长访谈.srt").write_text(subtitles, encoding="utf8")
    loc = page.locator
    page.goto(base, wait_until="domcontentloaded")
    check_pdf_keys(page)

    def open_document(name, tab):
        loc('#theory-tree [data-sub=""]').first.click()
        loc(f'#file-table-body tr[data-rel="{name}"]').click()
        if tab == "ocr":
            loc("#drawer-tab-btn-ocr").click()
        else:
            expect(loc("#drawer-tab-preview .text-preview")).to_be_visible()
        loc("#btn-drawer-fullscreen").click()
        expect(loc("#doc-drawer")).to_have_class(re.compile(r"\bfullscreen\b"))
        page.wait_for_function("state.drawerDoc && !state.drawerDoc._loadingFull")
        return loc(f"#drawer-tab-{tab}")

    # Measure the original sentence against the viewport, independent of the app's percent display.
    marker = """(pane, [text, jump]) => {
        const pre=pane.querySelector('.text-preview');
        let i=pre.textContent.indexOf(text);
        if(i<0)throw Error('target not loaded in '+pre.textContent.length+' characters');
        const walker=document.createTreeWalker(pre,NodeFilter.SHOW_TEXT);
        let node=walker.nextNode();
        while(node && node.length<=i){i-=node.length;node=walker.nextNode()}
        const range=document.createRange();
        range.setStart(node,i);range.setEnd(node,i+1);
        const distance=()=>range.getBoundingClientRect().top-pane.getBoundingClientRect().top;
        if(jump)pane.scrollTop+=distance()-32;
        return distance();
    }"""
    for name, tab, at in [("核对.docx","preview",170), ("手记.md","preview",1080), ("扫描件.pdf","ocr",1080)]:
        page.set_viewport_size({"width":1360,"height":900})
        pane = open_document(name, tab)
        quote = f"第{at}次访谈"
        pane.evaluate(marker, [quote, True])
        page.keyboard.press("Escape")
        expect(loc("#btn-drawer-close")).to_be_visible()
        page.wait_for_function("!state.readerPosWrites.size")
        before = engine.studio_store.get_annotation("theory", name)["reading_position"]
        assert before["tab"] == tab and before["offset"] > 0
        if tab == "ocr":
            assert before["page"] <= 1 and before["full"]
        page.keyboard.press("Escape")
        expect(loc("#doc-drawer")).to_be_hidden()
        page.wait_for_function("!state.readerPosWrites.size")
        assert engine.studio_store.get_annotation("theory", name)["reading_position"] == before
        page.reload(wait_until="domcontentloaded")
        page.set_viewport_size({"width":850,"height":760})
        pane = open_document(name, tab)
        page.evaluate("document.fonts.ready")
        page.wait_for_function("!state.readerPosWrites.size")
        distance = pane.evaluate(marker, [quote, False])
        assert -2 <= distance < 90, (name, distance)
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        expect(loc("#doc-drawer")).to_be_hidden()
        print("PASS: original paragraph resumed after resize and reload", name, distance)

    pane = open_document("长访谈.srt", "preview")
    check_sidebars(page, loc("#pr-text-outline-pane"))
    for key in ("ArrowDown", "PageDown"):
        page.keyboard.press(key)
        page.wait_for_function("document.getElementById('drawer-tab-preview').scrollTop > 100")
        page.keyboard.press("ArrowUp" if key == "ArrowDown" else "PageUp")
        page.wait_for_function("document.getElementById('drawer-tab-preview').scrollTop === 0")
    print("PASS: PDF and text keyboard navigation, sidebars and editing guards")
    loc('[data-pr-tfs="outline"]').click()
    last = loc("[data-pr-text-toc]").filter(has_text="02:20:00")
    expect(last).to_be_visible()
    last.click()
    page.wait_for_function("""() => {
        const pane=document.getElementById("drawer-tab-preview");
        return pane.scrollTop > 0.85 * (pane.scrollHeight - pane.clientHeight);
    }""")
    page.evaluate("""async()=>{const el=document.querySelector("#drawer-tab-preview");
      let prev=-1;for(let i=0;i<90;i++){await new Promise(requestAnimationFrame);
      if(prev===el.scrollTop)return;prev=el.scrollTop;}}""")
    distance = pane.evaluate(marker, ["第840段", False])
    assert -2 <= distance < 90, distance
    assert not requests
    print("PASS: long transcript 02:20:00 leads to turn 840, Unicode offset and local-only access")


if __name__ == "__main__":
    main(exercise)
