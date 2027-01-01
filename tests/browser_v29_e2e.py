"""Output filing, safe recovery and ASR confirmation. Synthetic files only."""

import os
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from tests.browser_menus import review_action
from tests.browser_research_e2e import main
from tests.test_rag_pipeline import _make_text_pdf
from tests.test_transcription import recording

OUTPUT = "05_阶段学术成果"


def exercise(page, engine, base, requests):
    root = engine.config.primary_dir / "default"
    pdf = root / "论文终稿.pdf"
    _make_text_pdf(pdf, ["Author conclusions for comparison only."])
    original = pdf.read_bytes()
    loc = page.locator
    page.goto(base, wait_until="domcontentloaded")
    expect(loc("#btn-new-primary-subkb")).to_be_enabled()
    loc("#btn-new-primary-subkb").click()
    loc("[data-fill-output]").click()
    name = loc("#modal-subkb-form input[name=name]")
    expect(name).to_have_value(OUTPUT)
    expect(name).to_be_focused()
    page.keyboard.press("Escape")
    assert not (root / OUTPUT).exists()
    loc("#btn-new-primary-subkb").click()
    loc("[data-fill-output]").click()
    loc("#btn-create-subkb-submit").click()
    expect(loc("#primary-tree")).to_contain_text("阶段学术成果")
    loc("#btn-new-primary-subkb").click()
    expect(loc("#modal-subkb-form")).to_contain_text("无需另建")
    expect(loc("[data-fill-output]")).to_have_count(0)
    page.keyboard.press("Escape")
    loc('#primary-tree [data-sub=""]').first.click()
    loc('tr[data-rel="论文终稿.pdf"] .act-move').click()
    expect(loc("#modal-move-form [name=target_sub_kb]")).to_have_value(OUTPUT)
    page.keyboard.press("Escape")
    assert pdf.read_bytes() == original and not list((root / OUTPUT).iterdir())
    loc("#nav-cleaning").click()
    expect(loc("#review-files")).to_contain_text("example")
    review_action(page, "import")
    upload = dict(name="论文初稿.md", mimeType="text/markdown", buffer="本组仅试行一次。".encode())
    loc("#review-upload").set_input_files([upload])
    expect(loc("[data-material-folder]")).to_have_value(OUTPUT)
    expect(loc("[data-material-reason]")).to_contain_text("作者文稿")
    page.keyboard.press("Escape")
    assert not list((root / OUTPUT).iterdir())
    review_action(page, "import")
    loc("#review-upload").set_input_files([upload])
    expect(loc("[data-material-folder]")).to_have_value(OUTPUT)
    with page.expect_response("**/api/file/upload*") as receipt:
        loc("#confirm-material-import").click()
    assert receipt.value.ok
    assert (root / OUTPUT / upload["name"]).read_bytes() == upload["buffer"]
    expect(loc('#review-files [data-file*="论文初稿"]')).to_have_count(0)
    print("PASS: optional template, reuse, author-output suggestion, cancel and import", flush=True)

    loc("#review-transcribe").click()
    form = loc("#recording-form")
    form.locator("[name=engine]").select_option("qwen4")
    form.locator("[name=mode]").select_option("both")
    form.locator("[name=recording]").set_input_files(
        [dict(name="模拟.wav", mimeType="audio/wav", buffer=recording(5))]
    )
    with patch("paper_rag.transcription.audio.CLIP_SECONDS", 3):
        form.locator("[type=submit]").click()
        expect(form).to_contain_text("最多 320 字")
        expect(form).to_contain_text("qwen-audio-4-asr")
        form.locator("details summary").last.click()
        expect(form).to_contain_text("0.0002")
        form.locator("[data-back]").click()
        form.locator("[name=carry_context]").uncheck()
        form.locator("[name=acoustic_scene]").select_option("near_field")
        form.locator("[type=submit]").click()
        expect(form).to_contain_text("按近场录音处理。不附上一片文字")
        page.keyboard.press("Escape")
    print("PASS: local Qwen 4 preview includes context and price before approval", flush=True)

    writes, reads = [], []

    def drop_receipt(route):
        writes.append(route.request.post_data_json)
        assert route.fetch().ok
        route.abort()

    def note_status(route):
        reads.append(route.request.post_data_json)
        route.continue_()

    page.route("**/api/review/job_start", drop_receipt)
    page.route("**/api/review/job_status", note_status)
    review_action(page, "start")
    loc("[name=review-method][value=agent]").check()
    loc("#review-agent").select_option("workbuddy")
    # Only an unclaimed local authorization. Never start a real assistant.
    expect(loc("#review-launch")).not_to_be_checked()
    expect(loc("#review-capacity")).to_be_hidden()
    loc("#review-preview").click()
    loc("#review-batch-details summary").click()
    expect(loc("#review-batch-details")).to_contain_text("批次数不等于模型调用次数")
    expect(loc(".rv-preview")).to_contain_text("一致性检查")
    assert not writes
    loc("#review-send").click()
    expect(loc("#review-send")).to_have_count(0)
    assert len(writes) == 1 and any(row.get("request_id") == writes[0]["request_id"] for row in reads)
    assert not requests
    page.reload(wait_until="domcontentloaded")
    loc("#nav-cleaning").click()
    review_action(page, "history")
    loc("[data-record]").first.click()
    host = loc(".rv-records")
    expect(host).to_contain_text(writes[0]["request_id"])
    expect(host).to_contain_text("最近进展")
    host.locator("details").filter(has_text="各稿进度").locator("summary").click()
    expect(host).to_contain_text("example.md")
    expect(host).not_to_contain_text("论文初稿")
    page.set_viewport_size(dict(width=446, height=820))
    host.locator("[data-coverage] summary").click()
    expect(host.locator("[data-batch-rows]")).to_contain_text("初校 · 第 1 段第 1 字")
    expect(host.locator("[data-batch-rows]")).to_contain_text("未开始")
    expect(host.locator("[data-batch-rows]")).to_contain_text("一致性检查")
    assert host.evaluate("el => el.scrollWidth<=el.clientWidth+2")
    if folder := os.getenv("PAPER_V29_SHOTS"):
        page.screenshot(path=str(Path(folder) / "record.png"))
    loc("[data-end-record]").click()
    expect(host).to_contain_text("已停止")
    expect(loc("[data-retry-record]")).to_be_enabled()
    page.keyboard.press("Escape")
    assert len(writes) == 1 and not requests
    print("PASS: lost receipt, reload, narrow history, stop and visible retry, no duplicate write")


if __name__ == "__main__":
    main(exercise)
