"""End to end with two real MCP stdio processes and synthetic assistant replies."""

import asyncio
import json
import os
import queue
import threading
from contextlib import contextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client
from playwright.sync_api import expect

from tests.browser_menus import select_panel
from tests.browser_comparison_e2e import seed
from tests.browser_research_e2e import main
from tests.test_qualitative_ai import reply


@contextmanager
def agent(config):
    commands = queue.Queue()
    answers = queue.Queue()

    async def run():
        params = StdioServerParameters(**config)
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            while True:
                args = await asyncio.to_thread(commands.get)
                if args is None:
                    return
                result = await session.call_tool(*args)
                answers.put(json.loads(result.content[0].text))

    def launch():
        try:
            asyncio.run(run())
        except Exception as exc:  # noqa: BLE001 - propagate client failures to the browser test thread
            answers.put(exc)

    thread = threading.Thread(target=launch, daemon=True)
    thread.start()

    def ask(tool, **data):
        commands.put((tool, data))
        result = answers.get(timeout=30)
        if isinstance(result, Exception):
            raise result
        return result

    try:
        yield ask
    finally:
        commands.put(None)
        thread.join(timeout=12)
        assert not thread.is_alive()


def exercise(page, engine, base, requests):
    seed(engine)
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator

    def q(name):
        return loc('[data-qa="' + name + '"]:visible').last

    def field(name):
        return loc('.qc-dialog[open] [name="' + name + '"]').last

    def shot(name):
        if where := os.getenv("QA_SHOTS"):
            page.screenshot(
                path=str(Path(where) / f"ai-{name}.png"), animations="disabled"
            )

    def check():
        assert page.evaluate("""()=>[...document.querySelectorAll(
        '.main-canvas,.qc-host,.qc-nav,.qc-main,.qc-index,.ev-dialog[open],.ev-dialog-body,.qai-preview,.qai-local'
        )].every(e=>!e.clientWidth||e.scrollWidth<=e.clientWidth+1)""")
        assert page.evaluate("""()=>{const a=document.querySelector('#btn-open-settings'),b=document.querySelector('#btn-notifications'),
         s=document.querySelector('.sidebar-scroll');
         return (innerHeight<820||s.scrollHeight<=s.clientHeight+1)&&Math.abs(a.offsetWidth-b.offsetWidth)<=1&&
         [...document.querySelectorAll('dialog[open] footer')].every(e=>e.getBoundingClientRect().bottom<=innerHeight+1)}""")

    def confirm():
        loc("dialog.action-dialog [value=ok]").click()

    loc("#nav-evidence").click()
    loc("#ev-qa").click()
    select_panel(page, "ai")
    q("help").click()
    config = json.loads(field("mcp").input_value())["mcpServers"][
        "paper-rag-qualitative"
    ]
    assert config["args"][-1] == base.rsplit(":", 1)[-1]
    field("config").select_option("TOML")
    assert "[mcp_servers.paper-rag-qualitative]" in field("mcp").input_value()
    page.keyboard.press("Escape")
    with agent(config) as first, agent(config) as second:
        start = first("claim_analysis_task")
        assert not start["authorized"]
        q("new-record").click()
        field("recipient").fill("模拟助手甲")
        field("question").fill("谁在替居民办事？")
        loc(".qc-dialog details summary").filter(has_text="授权码本").click()
        loc('.qc-dialog [name="codes"]').first.check()
        q("select-items").click()
        q("preview-task").click()
        expect(loc(".qai-preview")).to_contain_text("干部代办")
        q("next").click()
        expect(loc(".qai-preview")).to_contain_text("补交材料")
        q("prev").click()
        field("connection").fill("无效")
        q("grant").click()
        expect(loc(".qc-dialog .ev-error").last).to_contain_text("连接码无效")
        field("connection").fill(start["connection_code"])
        q("grant").click()
        expect(loc(".qai-coverage")).to_contain_text("尚未核收")
        a = first("claim_analysis_task")["task"]
        b = first("get_analysis_batch", task=a)
        assert len(b["units"]) == 2
        assert "error" in first("get_analysis_context", task=a, unit="U1")
        q("stop").click()
        confirm()
        expect(q("resume")).to_contain_text("重新授权")
        assert "error" in first("get_analysis_batch", task=a)
        q("resume").click()
        field("recipient").fill("模拟助手乙")
        q("preview-task").click()
        expect(field("resend")).to_be_visible()
        field("resend").check()
        field("connection").fill(second("claim_analysis_task")["connection_code"])
        q("grant").click()
        expect(q("stop")).to_be_visible()
        assert second("claim_analysis_task")["task"] == a
        batch = second("get_analysis_batch", task=a)
        assert "error" in second(
            "propose_analysis_plan",
            task=a,
            proposal="拒绝越界编码",
            query={"columns": ["K99"]},
        )
        proposed = second(
            "propose_analysis_plan",
            task=a,
            proposal="比较指定的编码",
            query={"columns": ["K1"], "view": "bar"},
        )
        assert proposed == {"recorded": True, "scope_changed": False}
        text = batch["units"][0]["text"]
        pos = text.index("干部代办")
        payload = reply(
            batch,
            [
                {
                    "start": pos,
                    "stop": pos + 4,
                    "quote": "干部代办",
                    "reason": "明确指出替代者",
                    "countercheck": "还需核实本人是否另行补件",
                    "new": {"name": "代办角色", "definition": "交由干部代办"},
                }
            ],
        )
        payload["units"][1].update(outcome="uncertain", reason="尚不明确由谁补交")
        assert second("submit_analysis_batch", task=a, **payload)["accepted"]
        assert second("finish_analysis_task", task=a)["finished"]
        expect(loc(".qai-coverage")).to_contain_text("全部核收", timeout=10000)
        expect(loc(".qai-reply")).to_have_count(2)
        for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
            page.set_viewport_size({"width": w, "height": h})
            check()
            shot(str(w))
        q("query-ideas").click()
        q("check-0").click()
        expect(field("view")).to_have_value("bar")
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        expect(loc(".qai-reply")).to_have_count(2)
        q("audit").click()
        expect(loc(".qc-dialog")).to_contain_text("模拟助手甲")
        expect(loc(".qc-dialog")).to_contain_text("模拟助手乙")
        page.keyboard.press("Escape")
        q("manifest").click()
        expect(loc(".qai-manifest .qa-entry")).to_have_count(2)
        page.keyboard.press("Escape")
        candidate = loc("[data-review]").first
        candidate.click()
        expect(loc(".qai-local mark")).to_have_text("干部代办")
        check()
        shot("approval")
        q("defer").click()
        expect(candidate).to_contain_text("已暂缓")
        candidate.click()
        field("name").fill("干部代送（人工修改）")
        field("note").fill("已核对来源")
        q("approve").click()
        confirm()
        expect(candidate).to_contain_text("已采纳")
        loc(".qai-reply [data-item]").click()
        expect(loc(".qa-quote")).to_have_text("干部代办")
        expect(loc(".qa-mark")).to_contain_text("干部代送（人工修改）")
        page.keyboard.press("Escape")
        candidate.click()
        q("undo").click()
        confirm()
        expect(candidate).to_contain_text("已撤回")
        loc("[data-review]").last.click()
        q("approve").click()
        expect(loc("[data-review]").last).to_contain_text("已核对")
        q("new-record").click()
        field("recipient").fill("模拟助手甲")
        field("question").fill("哪些材料需要补交？")
        field("mode").select_option("full")
        loc(".qai-documents .qc-pick-row").filter(has_text="窗口访谈").locator(
            "input"
        ).check()
        q("preview-task").click()
        expect(loc(".qc-dialog").last).to_contain_text("2 段")
        q("back-form").click()
        expect(field("question")).to_have_value("哪些材料需要补交？")
        page.keyboard.press("Escape")
        loc("#primary-project-select").select_option("项目乙")
        expect(loc("#qa-list")).to_contain_text("打开资料原文")
        select_panel(page, "ai")
        expect(loc(".qai-layout")).not_to_contain_text("模拟助手甲")
    assert not requests
    print(
        "PASS: real stdio, explicit scope, revoke, reauthorize, coverage, manual edit and undo, four widths and project switch"
    )


if __name__ == "__main__":
    main(exercise)
