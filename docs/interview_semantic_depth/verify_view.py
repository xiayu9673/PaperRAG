"""Optional browser smoke test. Only local report.html is loaded, no accounts or Studio server."""

from pathlib import Path

from playwright.sync_api import sync_playwright

page_url = Path(__file__).with_name("report.html").resolve().as_uri()
with sync_playwright() as pw:
    for channel in ("chrome", "msedge"):
        browser = pw.chromium.launch(channel=channel, headless=True)
        page = browser.new_page(offline=True)
        errors = []
        requests = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: requests.append(r.url))
        page.goto(page_url)
        page.set_default_timeout(2500)
        assert page.locator("aside button").count() == 64
        assert page.locator("#scores strong").all_text_contents() == [
            "3 / 64",
            "9 / 64",
            "57 / 64",
            "44 / 64",
            "47 / 64",
        ]
        page.select_option("#data", "held/equal")
        page.select_option("#filter", "down")
        assert page.locator("aside button").count() == 2
        assert sorted(k[:3] for k in page.locator("aside button").all_text_contents()) == ["K09", "Z19"]
        page.locator("aside button").last.click()
        assert "有明确发生年" in page.locator("#detail").inner_text()
        page.select_option("#data", "far/full")
        assert "没有符合条件" in page.locator("#detail").inner_text()
        page.select_option("#data", "contrast/equal")
        page.select_option("#filter", "all")
        for key in "QBCPSIH":
            page.select_option("#type", key)
            assert page.locator("aside button").count() == 6
            assert page.locator("tbody tr").count() == 5
        for width in [390, 850, 1180, 1440]:
            page.set_viewport_size({"width": width, "height": 800})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert not errors and requests == [page_url], (errors, requests)
        browser.close()
        print("PASS", channel, "local only, scores, regressions, empty state, seven families, 4 widths")
