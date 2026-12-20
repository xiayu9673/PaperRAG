"""Exercise the offline result reader. Set ENGINE to a locally installed Chromium channel."""

import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def run():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, channel=os.environ.get("ENGINE") or "chromium")
        ctx = browser.new_context(offline=True)
        p = ctx.new_page()
        errors = []
        network = []
        p.on("pageerror", lambda error: errors.append(str(error)))
        p.on(
            "request",
            lambda req: network.append(req.url) if req.url.startswith(("http:", "https:")) else None,
        )
        p.goto(Path(__file__).with_name("report.html").as_uri())
        p.set_default_timeout(3500)
        q = p.locator

        def fits():
            overflow = p.evaluate(
                """()=>[...document.querySelectorAll('body,main,article,.row,.side,.tools,nav')].filter(e=>e.clientWidth>0&&e.scrollWidth>e.clientWidth+1).map(e=>[e.tagName, e.className,e.clientWidth,e.scrollWidth,e.textContent.slice(0,17)])"""
            )
            assert not overflow, (width, overflow)

        def button(t):
            p.get_by_role("button", name=t, exact=True).click()

        def screen(name):
            if root := os.getenv("REPORT_SHOTS"):
                p.screenshot(path=str(Path(root) / (name + ".png")), full_page=True)

        for width, height in [(1360, 900), (1024, 820), (940, 820), (850, 760), (390, 844)]:
            p.set_viewport_size(dict(width=width, height=height))
            button("同句换证")
            expect(q("#state")).to_have_text("1 / 18")
            before = q(".quote").all_text_contents()
            expect(q("#ref")).to_contain_text("时间分歧")
            button("补证乙")
            expect(q("#ref")).to_contain_text("无需提示")
            button("补证丙")
            expect(q("#ref")).to_contain_text("依据不足")
            assert before == q(".quote").all_text_contents()
            expect(q("#facts mark")).to_have_count(4)
            fits()
            if width in (1360, 850):
                screen(f"trio-{width}")
            q("#domain").select_option("规")
            expect(q("#state")).to_have_text("1 / 6")
            button("上一题")
            expect(q("#state")).to_have_text("6 / 6")
            button("下一题")
            expect(q("#state")).to_have_text("1 / 6")
            button("P3 八个错例")
            expect(q("#state")).to_have_text("1 / 8")
            q("#rep summary").click()
            expect(q("#repeat .row")).to_have_count(4)
            button("反重力 · 原判读")
            fits()
            q("#rep summary").click()
            button("补证选择")
            q("#item").select_option("22")
            button("助手选一段")
            expect(q("#extra .chosen")).to_have_count(1)
            button("回指补证")
            expect(q("#extra .chosen")).to_have_count(2)
            expect(q("#extra")).to_contain_text("已引用")
            fits()
            if width == 1024:
                screen("route")
            button("依据复核")
            expect(q("#state")).to_have_text("1 / 12")
            q("#item").select_option("10")
            expect(q("#extra>div>div")).to_have_count(1)
            button("直接判断")
            expect(q("#state")).to_have_text("1 / 12")
            button("P3 全部")
            expect(q("#state")).to_have_text("1 / 38")
            fits()
        assert p.evaluate("Object.keys(all).length") == 140
        assert not errors and not network, (errors, network)
        browser.close()
        print("PASS offline reader, five widths, comparisons, scope, quotes and zero network requests")


if __name__ == "__main__":
    run()
