"""Check the synthetic reader offline in a disposable browser profile."""

import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def verify():
    url = Path(__file__).with_name("report.html").as_uri()
    with sync_playwright() as tool:
        b = tool.chromium.launch(channel=os.getenv("ENGINE", "chromium"), headless=True)
        p = b.new_page(offline=True)
        errors = []
        network = []
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.on("request", lambda r: network.append(r.url) if r.url.startswith("http") else None)
        p.set_default_timeout(3200)
        p.goto(url)
        q = p.locator
        assert p.evaluate("data.rows.length") == 25
        for width in (1360, 1024, 940, 850, 390):
            p.set_viewport_size(dict(width=width, height=820))
            for i in range(5):
                q("#groups button").nth(i).click()
                expect(q("#case option")).to_have_count(5)
                expect(q("#scores .read")).to_have_count(3)
                for k, word in enumerate(("相邻", "远距", "不选右侧补证")):
                    p.get_by_role("button", name=word, exact=True).click()
                    if k == 1:
                        expect(q("#note")).to_contain_text("自动带入 均未包含")
                    if k == 2:
                        expect(q("#note")).to_contain_text("右侧未获准")
                q("#case").select_option("4")
                expect(q("#heading")).to_contain_text(".4")
                q("#next").click()
                expect(q("#heading")).to_contain_text(".0")
                expect(q("#examples p")).to_have_count(3)
                assert p.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
        assert not errors and not network, (errors, network)
        b.close()
        print("PASS: five groups, 25 pairs, 3 conditions, 5 viewport sizes, no network.")


if __name__ == "__main__":
    verify()
