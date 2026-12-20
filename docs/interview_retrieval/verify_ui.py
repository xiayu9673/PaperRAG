"""Playwright check of the self-contained fictional replay, without a server."""

import os
from pathlib import Path

from playwright.sync_api import sync_playwright

from .fixture import ROOT


def main():
    with sync_playwright() as pw:
        for channel in ("chrome", "msedge"):
            browser = pw.chromium.launch(channel=channel, headless=True)
            try:
                page = browser.new_page(offline=True)
                page.set_default_timeout(3500)
                errors = []
                requests = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on(
                    "request", lambda q: requests.append(q.url) if not q.url.startswith("file:") else None
                )
                page.goto((ROOT / "report.html").as_uri())
                loc = page.locator
                assert loc("#table tr").count() == 9, errors
                page.keyboard.press("Tab")
                page.keyboard.press("Tab")
                assert page.evaluate("document.activeElement.matches('button:focus-visible')")
                for w, h in [(1360, 900), (1024, 820), (940, 820), (850, 760), (390, 844)]:
                    page.set_viewport_size(dict(width=w, height=h))
                    loc("#set").select_option("main")
                    loc("#case").select_option("Aa-A6")
                    loc('[data-arm="codex_even"] button').click()
                    assert "未入池" in loc("#rows").inner_text()
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    if path := os.environ.get("PR_STUDY_SHOTS"):
                        page.evaluate("scrollTo(0,0)")
                        page.screenshot(path=str(Path(path) / f"{channel}-{w}.png"))
                    loc("#swap").click()
                    loc("#show").click()
                    assert "公共汽车首次载客过桥" not in loc("#rows").inner_text()
                    loc("#swap").click()
                    loc('[data-arm="codex_full"] button').click()
                    loc("#show").click()
                    assert loc("#rows .record").count() == 301
                    loc("#filter").select_option("wrong")
                    loc("#next").click()
                    loc("#set").select_option("fresh")
                    assert loc("#case option").count() == 16
                    loc('[data-arm="codex_full"] button').click()
                    loc("#filter").select_option("wrong")
                    assert "没有符合条件" in loc("#state").inner_text()
                    loc("#rows button").click()
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                assert not errors and not requests, (errors, requests)
                print(
                    channel,
                    "PASS, two cohorts, five widths, keyboard, filters, withheld evidence and offline replay",
                )
            finally:
                browser.close()


if __name__ == "__main__":
    main()
