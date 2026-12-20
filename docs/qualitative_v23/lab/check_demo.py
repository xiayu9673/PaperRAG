"""Optional Chromium regression of the standalone synthetic example, no Studio or network."""
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

file = Path(__file__).resolve().parents[1]/"demo.html"
with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True, channel=os.getenv("QA_BROWSER", "chromium"))
    page = browser.new_page()
    page.set_default_timeout(2800)
    requests, errors = [], []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("request", lambda req: requests.append(req.url) if not req.url.startswith("file:") else None)
    page.route("https://**/*", lambda route: route.abort())
    page.route("http://**/*", lambda route: route.abort())
    find = page.locator
    def op(name):
        return find(f'[data-op="{name}"]')
    def click(name):
        op(name).click()
    def check_width():
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    try:
        for w,h in [(1360,900),(1024,820),(940,820),(850,760),(390,760)]:
            page.set_viewport_size({"width":w,"height":h})
            page.goto(file.as_uri())
            check_width()
            for k,v in enumerate([2,1,3]):
                find("#metric").select_option(str(k))
                expect(op("pick00")).to_have_text(str(v))
            if root := os.getenv("QA_PREVIEW_DIR"):
                page.screenshot(path=str(Path(root)/f"demo-{w}.png"),full_page=True)
            click("pick20")
            expect(find("aside")).to_contain_text("尚未问到")
            click("pick00")
            op("read0").focus()
            page.keyboard.press("Enter")
            expect(find("#dialog")).to_contain_text("干部仍要出行")
            page.keyboard.press("Escape")
            expect(op("read0")).to_be_focused()
            click("code0")
            check_width()
            find("textarea").fill('概念检验 <b>原话另存</b>')
            find('input[value="2"]').uncheck()
            find('#edit button[type=submit]').click()
            expect(op("pick00")).to_have_text("2")
            click("read0")
            expect(find("#dialog")).to_contain_text("<b>原话另存</b>")
            click("close")
            click("tab2")
            check_width()
            # Two events cite one reply. Both must point back to it.
            expect(op("read2")).to_have_count(2)
            op("read2").first.click()
            expect(find("#dialog")).to_contain_text("同一件事")
            click("close")
            click("back")
            click("pick10")
            click("toggle")
            click("review")
            expect(find("#dialog")).to_contain_text("可引用 2 条")
            expect(find("#dialog")).not_to_contain_text("补齐以后")
            click("close")
            click("toggle")
            click("tab3")
            check_width()
            click("run")
            click("go")
            expect(find("progress")).to_have_attribute("value","2")
            click("run")
            expect(find("#dialog")).not_to_contain_text("村干部替我送的")
            click("go")
            expect(find("progress")).to_have_attribute("value","4")
            click("accept")
            click("B")
            expect(op("pick10")).to_have_text("2")
            check_width()
            page.reload()
            click("tab3")
            for _ in range(2):
                click("run")
                click("go")
            click("reject")
            click("B")
            expect(op("pick10")).to_have_text("1")
            print("PASS",w,h)
        assert not errors and not requests,(errors,requests)
        print("No external request, no browser errors")
    finally:
        browser.close()
