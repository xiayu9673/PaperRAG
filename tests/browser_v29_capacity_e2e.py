"""A truncated provider reply, confirmed smaller retry, narrow review history."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from paper_rag.config import set_llm_config
from paper_rag.review_packing import Incomplete
from tests.browser_menus import review_action
from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    folder = engine.config.primary_dir / "default"
    sample = folder / "example.md"
    body = "情况仍在核对，不能视为已执行。" * 100
    text = "".join(f"说话人 1 00:{n:02}:00\n第{n}次观察。{body}\n" for n in range(30))
    sample.write_bytes(text.encode())
    assert not engine.sync_primary().errors
    set_llm_config(
        engine.config.config_path,
        provider="openai_compatible",
        base_url="https://service.invalid/v1",
        api_key="synthetic-demo",
        model="example",
    )
    calls = []

    def simulate(plan, batch, transport):
        calls.append((batch.check, [s["raw_id"] for s in batch.segments]))
        batch.usage = dict(input_tokens=120, output_tokens=36, total_tokens=156)
        if len(calls) == 2:
            raise Incomplete()
        return []

    loc = page.locator
    page.goto(base, wait_until="domcontentloaded")
    loc("#btn-open-settings").click()
    loc('[data-settings-tab="llm"]').click()
    loc("#review-price-settings summary").click()
    loc("#review-input-price").fill("1.5")
    loc("#review-output-price").fill("4")
    loc("#review-save-price").click()
    expect(loc("#review-price-settings")).to_contain_text("已保存当前服务")
    page.keyboard.press("Escape")
    loc("#nav-cleaning").click()
    loc('#review-files [data-file="example.md"]').click()
    expect(loc(".rv-turn").first).to_contain_text("核对")
    page.set_viewport_size(dict(width=446, height=820))
    with patch("paper_rag.review_jobs._ask", simulate):
        review_action(page, "start")
        loc('[name="review-method"][value="api"]').check()
        loc("#review-capacity summary").click()
        limits = loc("#review-capacity")
        expect(limits.locator("[name=context_limit]")).to_have_value("32768")
        limits.locator("[name=output_limit]").select_option("8192")
        limits.locator("[name=context_limit]").select_option("8192")
        expect(limits.locator("[name=output_limit]")).to_have_value("4096")
        # Playwright checks the parent select for to_be_disabled on an option.
        expect(limits.locator("[name=output_limit] option[value='8192']")).to_have_js_property(
            "disabled", True
        )
        limits.locator("[name=context_limit]").select_option("32768")
        assert limits.evaluate("n=>n.scrollWidth<=n.clientWidth+2")
        with page.expect_response("**/api/review/job_preview") as preview:
            loc("#review-preview").click()
        before = preview.value.json()
        assert before["batches"] > 12 and before["checks"] and not calls
        loc("#review-batch-details summary").click()
        expect(loc("#review-batch-details")).to_contain_text("32,768")
        assert loc(".rv-preview").evaluate("n=>n.scrollWidth<=n.clientWidth+2")
        if path := os.getenv("PAPER_V29_SHOTS"):
            page.screenshot(path=str(Path(path) / "v29-capacity.png"))
        loc("#review-send").click()
        loc("#btn-notifications").click()
        card = loc("#notification-center .review-job")
        expect(card).to_contain_text("回复不完整")
        assert len(calls) == 2
        with page.expect_response("**/api/review/job_preview") as retry:
            card.locator("[data-resume]").click()
        after = retry.value.json()
        assert after["done"] == 1 and after["split_retry"] and after["requests"] == before["requests"]
        expect(loc(".rv-form")).to_contain_text("只拆小")
        expect(loc(".rv-form")).to_contain_text("待处理稿件")
        assert len(calls) == 2
        page.keyboard.press("Escape")
        assert len(calls) == 2
        review_action(page, "history")
        loc("[data-record]").first.click()
        host = loc(".rv-records")
        expect(host).to_contain_text("输入 240")
        host.locator("[data-coverage] summary").click()
        coverage = host.locator("[data-batch-rows]")
        expect(coverage).to_contain_text("发言起点 00:00:00")
        expect(coverage).to_contain_text("已交付，未完整回交")
        expect(coverage).to_contain_text("未开始")
        coverage.locator("[data-batch-next]").click()
        expect(coverage).to_contain_text("第 13 批")
        coverage.locator("[data-batch-prev]").click()
        expect(coverage).to_contain_text("第 1 批")
        assert host.evaluate("n=>n.scrollWidth<=n.clientWidth+2")
        loc("[data-retry-record]").click()
        expect(loc(".rv-form")).to_contain_text("只拆小")
        assert len(calls) == 2
        loc("#review-send").click()
        loc("#btn-notifications").click()
        # During retry both "本批已完成" and the previous failure's
        # "已完成的批次保留" can appear before the last provider call.
        done = loc("#notification-center .review-job.done .task-card-title")
        expect(done).to_contain_text("已完成")
        assert len(calls) == 2 + after["requests"]
        assert calls.count(calls[0]) == 1 and calls[2][1] + calls[3][1] == calls[1][1]
        assert not requests and sample.read_bytes() == text.encode()
    print("PASS: capacity, cut, no retry on cancel, page ranges, charges and exact resume", flush=True)


if __name__ == "__main__":
    main(exercise)
