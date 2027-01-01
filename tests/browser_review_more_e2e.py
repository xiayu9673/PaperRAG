"""Additional native Studio checks, with a fresh browser, isolated files and a mock AI service."""
from __future__ import annotations

import json
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from playwright.sync_api import expect

from paper_rag.config import set_llm_config
from paper_rag.feedback import InputProblem
from tests.browser_menus import review_action, turn_action
from tests.browser_research_e2e import main


def download(page, button):
    with page.expect_download() as response:
        button.click()
    result = response.value
    assert result.failure() is None
    return result.path()


def exercise(page, engine, base, requests):
    folder = engine.config.primary_dir / "default"
    transcript = folder / "双溪.txt"
    original = ("说话人 1 00:00:01\n青何村，青何村的沟渠什么时候修好？\n"
                "说话人 2 00:00:06\n一八年……我记不准了，应该是一九年。\n"
                "说话人 1 00:00:13\n能回忆一下吗？\n说话人 2 00:00:17\n嗯。")
    transcript.write_bytes(original.encode())
    (engine.config.theory_dir / "合成公告.md").write_text(
        "# 合成公告\n\n青河村沟渠整修验收结果公示于二〇二〇年。", encoding="utf-8")
    assert not engine.sync_theory().errors and not engine.sync_primary().errors
    set_llm_config(engine.config.config_path, provider="openai_compatible",
                   api_key="synthetic-token", base_url="https://sample.test/v1", model="example")
    page.set_viewport_size({"width": 1024, "height": 768})
    # Exercise navigation before the first library response, even on fast machines.
    loading = []
    page.route("**/api/overview", lambda route: loading.append(route), times=1)
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator
    loc("#nav-cleaning").click()
    expect(loc("#review-segments")).to_contain_text("正在读取资料列表")
    assert len(loading) == 1
    loading[0].continue_()
    loc("#review-files-toggle").click()
    loc('#review-files [data-file="双溪.txt"]').click()
    expect(loc(".rv-turn")).to_have_count(4)
    assert loc("#view-cleaning").evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    loc("#review-glossary").click()
    loc("#review-import-file").set_input_files({
        "name": "样本.csv", "mimeType": "text/csv",
        "buffer": "标准写法,已知错写,类型,核验依据\n青河村,青何村,地名,模拟测试".encode("utf-8-sig")})
    expect(loc(".rv-terms")).to_contain_text("青河村")
    page.keyboard.press("Escape")

    turn_action(loc(".rv-turn").first, "edit")
    field = loc(".rv-form [name=original]")
    field.fill("青何村")
    expect(loc("#review-which")).to_be_visible()
    loc(".rv-form [name=which]").select_option(index=2)
    loc(".rv-form [name=suggestion]").fill("青河村")
    loc(".rv-form [type=submit]").click()
    expect(loc(".rv-diff")).to_contain_text("青河村")
    loc("[data-decision=approved]").click()
    expect(loc("#review-queue")).to_be_hidden()
    loc("[data-view-mode=corrected]").click()
    expect(loc(".rv-body").first).to_have_text("青何村，青河村的沟渠什么时候修好？")
    loc("#review-toggle-queue").click()
    loc("[data-decision=pending]").click()
    expect(loc(".rv-body").first).to_have_text("青何村，青何村的沟渠什么时候修好？")
    loc("[data-decision=approved]").click()
    expect(loc("[data-decision=pending]")).to_be_visible()
    loc("[data-hide-queue]").click()
    print("PASS: CSV import, repeated substring choice, approval, undo and reapproval", flush=True)

    turn_action(loc(".rv-turn").nth(1), "evidence")
    loc(".rv-form [name=query]").fill("沟渠")
    loc(".rv-form [type=submit]").click()
    hit = loc(".rv-evidence article").filter(has_text="合成公告").first
    hit.locator("[data-note]").click()
    assert "合成公告" in loc(".rv-form [name=evidence]").input_value()
    loc(".rv-form [name=suggestion]").fill("公告日期可能与施工日期不同，需核实。")
    loc(".rv-form [type=submit]").click()
    loc("[data-decision=approved]").click()
    expect(loc(".rv-turn .rv-footnote")).to_contain_text("合成公告")
    expect(loc(".rv-body").nth(1)).to_contain_text("我记不准了")
    review_action(page, "export")
    loc(".rv-form [name=target]").select_option("corrected")
    path = download(page, loc(".rv-form [type=submit]"))
    text = "\n".join(p.text for p in Document(str(path)).paragraphs)
    assert "青何村，青河村" in text and "合成公告" in text and "我记不准了" in text
    review_action(page, "export")
    loc(".rv-form [name=target]").select_option("history")
    loc(".rv-form [name=format]").select_option("md")
    md = download(page, loc(".rv-form [type=submit]")).read_text(encoding="utf-8")
    assert "青河村" in md and "青何村" in md
    loc("#btn-project-menu").click()
    loc("#btn-delete-project").click()
    expect(loc("#review-delete-info")).to_contain_text("词条")
    archive = download(page, loc("#review-project-export"))
    with ZipFile(archive) as zf:
        manifest = json.loads(zf.read("项目清单.json"))
        assert manifest["project"] == "default" and manifest["terms"][0]["canonical"] == "青河村"
        assert any(k.endswith("/history.md") for k in zf.namelist())
    page.keyboard.press("Escape")
    assert transcript.read_bytes() == original.encode()
    print("PASS: factual side note, DOCX/Markdown export, project archive before removal, no source changes", flush=True)

    loc("#btn-open-settings").click()
    loc('[data-settings-tab="llm"]').click()
    loc("#review-price-settings summary").click()
    expect(loc("#review-save-price")).to_be_enabled()
    loc("#review-input-price").fill("1")
    loc("#review-output-price").fill("2")
    loc("#review-save-price").click()
    expect(loc("#review-price-settings")).to_contain_text("已保存当前服务")
    loc('[data-settings-tab="mcp"]').click()
    loc("#review-agent-settings summary").click()
    expect(loc("#review-agent-settings [data-copy]")).to_be_enabled()
    assert "paper-rag-review" in loc("#review-agent-settings textarea").input_value()
    skill = download(page, loc("#review-agent-settings [data-skill]"))
    assert "paper-rag-review" in skill.read_text(encoding="utf-8")
    page.keyboard.press("Escape")
    review_action(page, "start")
    expect(loc("#review-capacity")).to_be_hidden()
    loc('[name="review-method"][value="api"]').check()
    expect(loc("#review-capacity")).to_be_visible()
    loc("#review-capacity summary").click()
    loc("#review-capacity [name=context_limit]").select_option("16384")
    loc("#review-capacity [name=output_limit]").select_option("2048")
    loc("#review-select-all").click()
    loc("#review-preview").click()
    expect(loc(".rv-preview")).to_contain_text("预计费用")
    loc("#review-batch-details summary").click()
    expect(loc("#review-batch-details")).to_contain_text("16,384")
    expect(loc("#review-batch-details")).to_contain_text("2,048")
    sent = []

    def check_batch(plan, batch, transport):
        assert plan.options["context_limit"] == 16384 and plan.options["output_limit"] == 2048
        assert batch.wire_bytes + 2048 + 128 <= 16384
        sent.append((batch.path, batch.check))
        if len(sent) == 2:
            raise InputProblem("模拟本批失败")
        return []

    with patch("paper_rag.review_jobs._ask", check_batch):
        loc("#review-send").click()
        loc("#btn-notifications").click()
        card = loc("#notification-center .review-job")
        expect(card).to_contain_text("模拟本批失败")
        assert len(sent) == 2
        page.reload(wait_until="domcontentloaded")
        loc("#nav-cleaning").click()
        loc("#btn-notifications").click()
        card.locator("[data-resume]").click()
        expect(loc(".rv-preview")).to_contain_text("已完成 1 批")
        assert len(sent) == 2
        # Measure the actual button transition, including jobs that finish before click() returns.
        loc("#notification-label").evaluate("""label=>{
            const times=window.reviewNoticeTimes={};
            const observer=new MutationObserver(()=>{
                if(label.textContent==="清洗完成") times.start ??= performance.now();
                if(label.textContent==="通知中心" && times.start!==undefined){
                    times.elapsed=performance.now()-times.start;
                    observer.disconnect();
                }
            });
            observer.observe(label,{childList:true,characterData:true,subtree:true});
        }""")
        loc("#review-send").click()
        expect(loc("#notification-center")).to_be_hidden()
        expect(loc("#notification-label")).to_have_text("清洗完成")
        expect(loc("#notification-label")).to_have_text("通知中心", timeout=5000)
        elapsed=page.evaluate("window.reviewNoticeTimes.elapsed")
        assert 2700 <= elapsed <= 5000, elapsed
        print(f"PASS: notification completion label reverted after {elapsed:.0f} ms", flush=True)
        loc("#btn-notifications").click()
        expect(card).to_have_count(1)
        expect(card).to_contain_text("校对完成")
        page.reload(wait_until="domcontentloaded")
        loc("#btn-notifications").click()
        expect(card).to_have_count(1)
        expect(card).to_contain_text("校对完成")
        expect(card.locator("[data-resume]")).to_have_count(0)
        expect(loc("#notification-label")).to_have_text("通知中心")
        loc("#btn-close-notifications").click()
        assert sent[1] == sent[2] and sent.count(sent[0]) == 1
    assert requests == []
    assert transcript.read_bytes() == original.encode()
    print("PASS: model price settings, restricted MCP config and Skill, reload, retry unfinished batches only", flush=True)

    draft = folder / "整理测试.txt"
    content = "采访者 00:00:01\n当地群众,参与沟渠整修;共同制定章程。\n受访者 00:00:07\n试音。\n受访者 00:00:09\n嗯。"
    draft.write_bytes(content.encode())
    page.evaluate("openReview('default','整理测试.txt')")
    expect(loc(".rv-turn")).to_have_count(3)
    review_action(page, "start")
    loc("#review-preview").click()
    loc("[data-preview-format]").click()
    expect(loc(".rv-form .rv-diff")).to_have_count(2)
    loc(".rv-form [type=submit]").click()
    expect(loc(".rv-proposal")).to_contain_text("折叠片段")
    loc("[data-decision=approved]").click()
    expect(loc("#review-queue")).to_be_hidden()
    loc("[data-view-mode=readable]").click()
    expect(loc(".rv-turn").first).to_contain_text("当地群众，参与沟渠整修；共同制定章程。")
    expect(loc(".rv-turn").last).to_contain_text("嗯。")
    loc(".rv-turn").nth(1).locator("summary").click()
    expect(loc(".rv-turn").nth(1).locator(".rv-body")).to_be_visible()
    loc("[data-view-mode=original]").click()
    expect(loc(".rv-turn").first).to_contain_text("当地群众,参与沟渠整修;共同制定章程。")
    assert draft.read_bytes() == content.encode()
    loc("#review-confirm").click()
    loc("dialog.action-dialog").get_by_text("确认使用校对稿").click()
    expect(loc("#review-confirm")).to_have_text("退回原稿")
    draft.write_bytes((content + "\n采访者：谢谢。").encode())
    assert not engine.sync_primary().errors
    notice = "原件已更新，校对稿待重新核对"
    loc("#nav-search").click()
    loc('#search-kb-toggle [data-kb=primary]').click()
    loc("#search-exact").fill("谢谢")
    loc("#btn-run-search").click()
    loc(".hit-card").filter(has_text=notice).get_by_text("查看原文").first.click()
    expect(loc(".reading-window")).to_contain_text(notice)
    expect(loc(".matched-passage mark").first).to_have_text("谢谢")
    page.keyboard.press("Escape")
    loc("#btn-global-search").click()
    loc("#global-search-input").fill("谢谢")
    loc("#btn-gsearch-fulltext").click()
    loc(".gsearch-item").filter(has_text=notice).first.click()
    expect(loc(".reading-window")).to_contain_text(notice)
    page.keyboard.press("Escape")
    print("PASS: resynced replacement visible with review warning in both searches and original preview")
    page.evaluate("openReview('default','整理测试.txt')")
    expect(loc("#review-start")).to_be_disabled()
    loc("#review-rebase").click()
    loc("dialog [value=ok]").click()
    expect(loc("#review-notice")).to_contain_text("重新定位")
    expect(loc("#review-toggle-queue")).to_contain_text("待核对 3 条")
    expect(loc(".rv-turn")).to_have_count(4)
    print("PASS: approval of previewed formatting only, reversible fold, protected short reply, reapproval after edits")


    # Separate the model PUT from a price write, including the partial-success retry.
    writes = []
    def record_settings(request):
        if request.url.endswith("/api/review/job_price") or (
                request.method == "PUT" and request.url.endswith("/api/settings/llm")):
            writes.append(request.url.rsplit("/", 1)[-1])
    page.on("request", record_settings)

    def open_price():
        loc("#btn-open-settings").click()
        loc('[data-settings-tab="llm"]').click()
        loc("#review-price-settings summary").click()
        expect(loc("#review-save-price")).to_be_enabled()

    open_price()
    unit_in, unit_out = loc("#review-input-price"), loc("#review-output-price")
    save = loc("#btn-llm-save")
    unit_in.fill("1000000001")
    save.click()
    expect(loc("#review-price-settings [role=status]")).to_contain_text("10 亿")
    unit_in.fill("0.0000001")
    loc("#review-save-price").click()
    expect(loc("#review-price-settings [role=status]")).to_contain_text("六位小数")
    assert writes == []
    unit_in.fill("0.000001")
    unit_out.fill("1000000000")
    loc("#llm-clear-key").check()
    save.click()
    expect(loc("#llm-test-result")).to_contain_text("密钥已清空，清洗单价未保存")
    expect(loc("#llm-clear-key")).not_to_be_checked()
    expect(loc("#llm-key-note")).to_be_empty()
    save.click()
    expect(loc("#llm-test-result")).to_contain_text("密钥未设置，清洗单价未保存")
    expect(unit_in).to_have_value("0.000001")
    expect(unit_out).to_have_value("1000000000")
    assert writes == ["llm", "llm"]
    loc("#llm-api-key").fill("synthetic-retry")
    save.click()
    expect(save).to_be_hidden()
    assert writes[-2:] == ["llm", "job_price"]

    open_price()
    expect(unit_in).to_have_value("0.000001")
    expect(unit_out).to_have_value("1000000000")
    unit_in.fill("0")
    save.click()
    loc("dialog.action-dialog [value=ok]").click()
    expect(save).to_be_hidden()
    open_price()
    expect(unit_in).to_have_value("0")
    writes.clear()
    loc("#llm-model-input").fill("example-second")
    unit_in.fill("0.0")
    save.click()
    loc("dialog.action-dialog [value=cancel]").click()
    assert writes == []
    page.keyboard.press("Escape")
    open_price()
    loc("#llm-model-input").fill("example-second")
    save.click()
    expect(save).to_be_hidden()
    assert writes == ["llm"]
    open_price()
    expect(unit_in).to_be_empty()
    expect(unit_out).to_be_empty()
    page.keyboard.press("Escape")
    print("PASS: price boundaries, missing key retry, free-rate confirmation and model isolation")


if __name__ == "__main__":
    main(exercise)
