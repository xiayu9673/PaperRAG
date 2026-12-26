"""UI flows with isolated password vault + synthetic local transport. No OS key store or network."""

import json
import os
import socket
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from paper_rag.config import set_llm_config
from paper_rag.evidence_routes import Evidence
from paper_rag.review_core import ReviewCore
from paper_rag.web_server import create_app
from tests.browser_menus import evidence_action, review_action
from tests.test_review_pipeline import _write_test_config, make_engine

PASSWORD = "synthetic-password"
FIRST = "样例访谈甲.txt"
LINE = "🙂我叫江墨兰，补贴600元。后来喊我小江。"


def run(page, base, root, received, channel):
    loc = page.locator

    def button(a):
        return loc(f'.prv [data-pr="{a}"]').first

    def click(a):
        button(a).click()
        page.wait_for_function('!document.querySelector("#pr-main[aria-busy=true]")')
        if loc("#pr-error").is_visible():
            raise AssertionError(loc("#pr-error").inner_text())

    def shot(name):
        if out := os.getenv("PRIVACY_SHOTS"):
            page.screenshot(path=str(Path(out) / f"{channel}-{name}.png"))

    def select(t, quote):
        loc("#pr-" + t).evaluate(
            "(e,q)=>{const i=e.value.indexOf(q);if(i<0)throw Error('no quote');e.focus();e.setSelectionRange(i,i+q.length)}",
            quote,
        )

    def width():
        assert not page.evaluate(
            """()=>[...document.querySelectorAll('.prv[open],#pr-main,.prv-grid,.prv-actions,.prv-list,.prv article,#review-reader-head,.view.active,.main-canvas')].filter(e=>e.clientWidth&&e.scrollWidth>e.clientWidth+1).map(e=>[e.className,e.clientWidth,e.scrollWidth])"""
        )

    page.goto(base, wait_until="domcontentloaded")
    loc("#nav-cleaning").click()
    loc(f'#review-files [data-file="{FIRST}"]').click()
    review_action(page, "privacy")
    loc("#pr-mode").select_option("password")
    loc("#pr-secret").fill(PASSWORD)
    loc("#pr-again").fill(PASSWORD)
    click("unlock")
    expect(loc("[data-source]:checked")).to_have_count(1)
    loc(".prv-file").filter(has_text="访谈乙").locator("input").check()
    click("add")
    expect(loc("#pr-copy")).to_contain_text("600元")
    for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
        page.set_viewport_size({"width": w, "height": h})
        width()
        shot(str(w))
    for v in ("江墨兰", "小江"):
        item = loc('[data-pr="pick"]').filter(has_text=v)
        item.click()
        if "待核对" in item.inner_text():
            click("mask")
    loc('[data-pr="pick"]').filter(has_text="江墨兰").click()
    click("relate")
    loc("#pr-other").select_option(
        label=next(s for s in loc("#pr-other option").all_text_contents() if "小江" in s)
    )
    click("same")
    loc(".prv-actions summary").filter(has_text="更改此人代号").click()
    loc("#pr-code").fill("受访者07")
    click("rename")
    assert loc("#pr-copy").inner_text().count("受访者07") == 2
    assert "江墨兰" not in loc("#pr-copy").inner_text()
    click("approve")
    click("approve")
    click("preview")
    expect(loc("#pr-final")).to_have_value(__import__("re").compile(".*600元.*", __import__("re").S))
    select("final", "600元")
    click("locate")
    click("origin")
    assert loc("#pr-text").evaluate("e=>e.value.slice(e.selectionStart,e.selectionEnd)") == "600元"
    click("preview")
    loc("#pr-purpose").select_option("share")
    page.wait_for_function('!document.querySelector("#pr-main[aria-busy=true]")')
    loc("#pr-format").select_option("docx")
    page.wait_for_function('!document.querySelector("#pr-main[aria-busy=true]")')
    click("export")
    assert len(list((root / "out").glob("*.docx"))) == 1
    click("back")
    assert not received
    click("ai")
    loc("#pr-client").select_option("api")
    loc("[data-ref]").nth(1).select_option("pool")
    click("plan")
    assert all(x not in loc("#pr-main").inner_text() for x in ("江墨兰", "受访者07")) and not received
    click("start")
    expect(button("follow")).to_be_visible()
    click("follow")
    assert len(received) == 1
    click("start")
    expect(button("again")).to_be_visible()
    shot("history")
    page.keyboard.press("Escape")
    expect(loc("#review-more-btn")).to_be_focused()
    loc("#nav-evidence").click()
    loc(".ev-entry button").filter(has_text="600元").first.click()
    loc("#ev-privacy-here").click()
    loc("#pr-secret").fill(PASSWORD)
    click("unlock")
    assert loc("#pr-text").evaluate("e=>e.value.slice(e.selectionStart,e.selectionEnd)") == "600元"
    expect(loc("#pr-copy")).not_to_contain_text("江墨兰")
    page.keyboard.press("Escape")
    evidence_action(page, "privacy")
    expect(loc("#pr-secret")).to_be_visible()
    page.keyboard.press("Escape")
    # The coding view must return to the same quotation, without inheriting a vault session.
    loc("#ev-qa").click()
    loc("#qa-list .qa-entry").filter(has_text="600元").click()
    expect(loc(".qa-quote")).to_have_text("600元")
    draft=loc('.qa-dialog [name="name"]')
    draft.fill("金额口径待核")
    review=loc('.qa-dialog [data-qa="privacy-here"]')
    review.click()
    loc("#pr-secret").fill(PASSWORD)
    click("unlock")
    assert loc("#pr-text").evaluate("e=>e.value.slice(e.selectionStart,e.selectionEnd)")=="600元"
    expect(loc("#pr-copy")).not_to_contain_text("江墨兰")
    page.keyboard.press("Escape")
    expect(review).to_be_focused()
    expect(draft).to_have_value("金额口径待核")
    loc('.qa-dialog [data-qa="assign"]').click()
    expect(loc("#qa-list")).to_contain_text("金额口径待核")
    expect(loc("#qa-list .qa-entry")).to_have_count(1)
    assert "江墨兰" not in str(received) and len(received) == 2


def main(channel):
    with tempfile.TemporaryDirectory(prefix="privacy-ui-") as tmp, socket.socket() as sock:
        root = Path(tmp).resolve()
        cfg = _write_test_config(root)
        price = {"model": "demo", "provider": "openai_compatible", "base_url": "https://example.invalid/v1"}
        set_llm_config(cfg, **price, api_key="only-synthetic")
        with closing(make_engine(cfg)) as engine:
            folder = engine.config.primary_dir / "default"
            folder.mkdir()
            for path, text in [(FIRST, LINE), ("样例访谈乙.txt", "他说自己是江墨兰，同名的还有一位司机。")]:
                (folder / path).write_text(
                    "说话人 1 00:00:02\n" + text + "\n说话人 2 00:01:00\n普通研究事实。", encoding="utf8"
                )
            assert not engine.sync_primary().errors
            evidence = Evidence(engine, ReviewCore(engine))
            scope = evidence.handle("open", {"project": "default"})
            entry = evidence.handle(
                "prepare",
                dict(
                    scope, kb="primary", source_project="default", rel_path=FIRST, edition="original", unit=0
                ),
            )
            i = LINE.index("600元")
            evidence.handle(
                "items",
                dict(scope, ticket=entry["ticket"], start=i, stop=i + 4, exact="600元", themes=[], memo=""),
            )
            received = []

            def fake(**kw):
                received.append(kw["messages"])
                data = json.loads(kw["messages"][1]["content"])
                if "directory" in data:
                    return '{"read":["S1"]}'
                return json.dumps({"read": list(data["rows"]), "opinions": []})

            sock.bind(("127.0.0.1", 0))
            base = f"http://127.0.0.1:{sock.getsockname()[1]}"
            app = create_app(
                engine=engine,
                privacy_root_override=root / "vault",
                downloads_dir_override=root / "out",
                llm_transport_override=fake,
            )
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(0.05)
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True, channel=channel)
                    page = browser.new_page(viewport={"width": 1360, "height": 900})
                    page.set_default_timeout(6000)
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.route(
                        "**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort()
                    )
                    assert page.request.post(
                        base + "/api/review/job_price",
                        headers={"Origin": base},
                        data=dict(price, input=1, output=2, currency="CNY"),
                    ).ok
                    try:
                        run(page, base, root, received, channel)
                    finally:
                        if errors:
                            print(errors)
                        if out := os.getenv("PRIVACY_SHOTS"):
                            page.screenshot(path=str(Path(out) / (channel + "-last.png")))
                        browser.close()
                    assert not errors
            finally:
                server.should_exit = True
                thread.join(8)
    print("PASS", channel, "isolated dual-entry privacy flow")


if __name__ == "__main__":
    main(os.getenv("PRIVACY_BROWSER", "chrome"))
