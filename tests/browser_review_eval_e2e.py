"""End-to-end quality review on fictional sources. No network model or personal library."""

import json
import os
from pathlib import Path

from playwright.sync_api import expect

from paper_rag.config import set_llm_config
from paper_rag.review_core import ReviewCore
from paper_rag.review_eval.offline import restore
from tests.browser_menus import review_action
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    file = engine.config.primary_dir / "default" / "河道维护访谈.txt"
    file.write_text(
        "说话人 1 00:00:01\n当时去过几次？\n说话人 2 00:00:06\n俺从新桥村回到新乔村。\n"
        "说话人 2 00:00:12\n那还用我去吗",
        encoding="utf8",
    )
    initial = file.read_bytes()
    engine.sync_primary()
    price = {"provider": "openai_compatible", "base_url": "https://example.test/v1", "model": "demo"}
    set_llm_config(engine.config.config_path, **price, api_key="synthetic-demo")
    core = ReviewCore(engine)
    scope = {"project": "default", "rel_path": file.name}
    before = core.handle("open", scope)
    scope["version"] = before["version"]
    for n, original, suggestion in [(1, "俺", "我"), (2, "吗", "吗？")]:
        core.handle(
            "propose",
            dict(
                scope,
                segment_id=before["segments"][n]["id"],
                type="text",
                original=original,
                suggestion=suggestion,
            ),
        )
        item = core.handle("open", scope)["proposals"][-1]
        core.handle("decide", dict(scope, id=item["id"], status="approved"))
    loc = page.locator

    def button(name):
        return loc(f'dialog.qe [data-eval="{name}"]')

    def shot(label):
        if folder := os.getenv("PAPER_EVAL_SHOTS"):
            page.screenshot(path=str(Path(folder) / (label + ".png")))

    def download(name):
        with page.expect_download() as pending:
            button(name).click()
            loc("dialog.action-dialog .btn-primary").click()
        return pending.value.path().read_text(encoding="utf8")

    page.goto(base, wait_until="domcontentloaded")
    loc("#nav-cleaning").click()
    loc(f'#review-files [data-file="{file.name}"]').click()
    review_action(page, "evaluate")
    expect(loc("#qe-edition")).to_have_value("draft")
    shot("start")
    blank = [json.loads(line) for line in download("template").splitlines()]
    assert all(not row["reviewed"] for row in blank)
    for row in blank:
        row["reviewed"] = True
        if row["field"] == "body" and row["text"].startswith("俺"):
            row["marks"] = [
                {"start": 2, "end": 5, "action": "correct", "original": "新桥村", "accepted": ["新乔村"]},
                {"start": 0, "end": 1, "action": "keep", "original": "俺", "accepted": []},
            ]
        if row["field"] == "body" and row["text"].endswith("吗"):
            row["marks"] = [{"start": 5, "end": 6, "action": "correct", "original": "吗", "accepted": ["嘛"]}]
    loc("#qe-file").set_input_files(
        {"name": "gold.jsonl", "mimeType": "text/plain", "buffer": "\n".join(map(json.dumps, blank)).encode()}
    )
    loc("#qe-main summary").click()
    loc("#qe-segment").select_option("S000002")
    loc("#qe-context").fill("来自独立现场记录")
    button("create").click()
    expect(loc("#qe-list button")).to_have_count(4)
    expect(loc("#qe-detail")).to_contain_text("高风险")
    for width, height in [(1360, 900), (1024, 820), (940, 820), (850, 760)]:
        page.set_viewport_size({"width": width, "height": height})
        assert not page.evaluate("""()=>[...document.querySelectorAll(
        'dialog.qe,#qe-main,#qe-list,#qe-detail,.qe-columns,.qe-bar,.qe-compare,#review-reader-head'
        )].some(e=>e.clientWidth>0 && e.scrollWidth>e.clientWidth+1)""")
        shot(f"review-{width}")
    loc("#qe-filter").select_option("M")
    expect(loc("#qe-list button")).to_have_count(2)
    loc("#qe-list button").last.click()
    expect(loc("#qe-detail mark").first).to_have_text("吗")
    expect(button("listen")).to_be_visible()
    loc("#qe-note").fill("待确认语气 <img onerror=alert(1)>")
    loc("#qe-decision button").click()
    expect(loc("#qe-detail p.qe-record")).to_contain_text("待确认语气")
    expect(loc("#qe-detail img")).to_have_count(0)
    button("locate").click()
    expect(loc(".rv-active .rv-body mark")).to_have_text("吗")
    expect(loc("#review-evaluate")).to_have_text("返回质量评测")
    review_action(page, "evaluate")
    expect(loc("#qe-filter")).to_have_value("M")
    expect(loc("#qe-detail p.qe-record")).to_contain_text("待确认语气")
    button("stats").click()
    expect(loc("#qe-main")).to_contain_text("触及保留范围 1 / 1 处")
    shot("stats")
    button("points").click()
    report = restore(json.loads(download("export")))
    assert report["summary"]["points"] == 4
    assert not requests
    res = page.request.post(
        base + "/api/review/job_price",
        headers={"Origin": base},
        data=dict(**price, input=1.5, output=8, currency="CNY"),
    )
    assert res.ok
    button("review").click()
    loc("#qe-client").select_option("antigravity")
    expect(loc("#qe-model")).to_have_value("gemini-4-neon-xhigh")
    assert not requests
    loc("#qe-client").select_option("api")
    button("preview").click()
    expect(loc("#qe-consent")).to_contain_text("本次发送 3 段")
    expect(loc("#qe-consent")).not_to_contain_text("来自独立现场记录")
    loc("#qe-share").check()
    expect(button("start")).to_have_count(0)
    button("preview").click()
    expect(loc("#qe-consent")).to_contain_text("来自独立现场记录")
    assert not requests
    button("start").click()
    expect(loc("#qe-main")).to_contain_text("本批意见不完整", timeout=10000)
    assert len(requests) == 1 and "新乔村" in str(requests[0]) and "待确认语气" not in str(requests[0])
    loc("#qe-filter").select_option("M")
    loc("#qe-list button").first.click()
    button("revise").click()
    expect(loc(".rv-form [name=original]")).to_have_value("新桥村")
    loc(".rv-form [name=suggestion]").fill("新乔村")
    loc(".rv-form [type=submit]").click()
    expect(loc(".rv-form")).to_have_count(0)
    review_action(page, "evaluate")
    expect(loc("#qe-main")).to_contain_text("历史快照")
    expect(button("revise")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(loc("dialog.qe")).to_have_count(0)
    expect(loc("#review-more-btn")).to_be_focused()
    after = core.handle("open", scope)
    assert file.read_bytes() == initial and not after["confirmed"] and after["pending"] == 1
    print("PASS: independent scores, replay, consent, failure, return to original and manual proposal")


if __name__ == "__main__":
    main(exercise)
