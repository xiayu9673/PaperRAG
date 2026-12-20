"""No remote request. Test both offline ballots and local audio binding using synthetic files."""

import json
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from paper_rag.review_eval.pilot import compare, prepare
from tests.test_review_pilot import fixtures


def main():
    with tempfile.TemporaryDirectory() as d, sync_playwright() as p:
        root = Path(d)
        cases = fixtures(root)
        folder = root / "blind"
        prepare(cases, folder)
        receipt = json.loads((folder / "配对凭据.json").read_text("utf8"))
        results = []
        browser = p.chromium.launch(headless=True, channel="chromium")
        for role in ("A", "B"):
            page = browser.new_page(viewport={"width": 850, "height": 760})
            requests = []
            errors = []
            page.on("request", lambda r, requests=requests: requests.append(r.url))
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.set_default_timeout(5000)
            url = (folder / role / "开始盲标.html").as_uri()
            page.goto(url)
            at = page.locator
            expect(at("#slot")).to_have_text(role)
            expect(at("#submit")).to_be_disabled()
            assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
            at("#audiofiles").set_input_files([root / "blind" / "配对凭据.json"])
            expect(at("#msg")).to_contain_text("不匹配")
            at("#audiofiles").set_input_files(list(root.glob("*.wav")))
            expect(at("#sound")).to_contain_text("6 / 6")
            at("#reviewer").fill("tester" + role)
            at("#guide summary").click()
            at("#source").evaluate("t=>{t.setSelectionRange(2,3); t.dispatchEvent(new Event('select'))}")
            at("#action").select_option("keep")
            at("#add").click()
            expect(at("#marks")).to_contain_text("没")
            with page.expect_download() as download:
                at("#save").click()
            checkpoint = root / f"{role}.json"
            download.value.save_as(checkpoint)
            at("#marks button").click()
            page.on("dialog", lambda dlg: dlg.accept())
            at("#resume").set_input_files(checkpoint)
            expect(at("#marks")).to_contain_text("没")
            for _ in range(6):
                at("#heard").check()
                at("#done").click()
                at("#done").click()
                expect(at("#add")).to_be_disabled()
                at("#done").click()
            at("#attest").check()
            expect(at("#submit")).to_be_enabled()
            with page.expect_download() as export:
                at("#submit").click()
            results.append(json.loads(export.value.path().read_text("utf8")))
            assert all(q == url or q.startswith("blob:") for q in requests)
            assert not errors, errors
            page.close()
        browser.close()
        result = compare(cases, receipt, *results)
        assert result["paired_fields"] == 18 and result["excluded"] == 6
        print("PASS: both local ballots, mismatched audio, progress, annotation, submit and blind comparison")


if __name__ == "__main__":
    main()
