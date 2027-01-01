"""Exercise the general MCP diagnostic on a temporary Studio library with no AI calls."""
from playwright.sync_api import expect

from tests.browser_research_e2e import main


def exercise(page, engine, base, requests):
    loc = page.locator
    url = base + "/api/settings/mcp/check"
    pending, calls = [], []

    def intercept(route):
        calls.append(route.request)
        pending.append(route)

    # Keep both clipboard writes and delayed responses inside the fixture.
    page.add_init_script("""Object.defineProperty(navigator, "clipboard", {
        value: {writeText: async text => { window.lastCopy = text; }}
    });""")
    page.route(url, intercept)
    page.goto(base + "/#mcp", wait_until="domcontentloaded")
    panel = loc("#mcp-check")
    toggle = loc("#mcp-check > summary")
    mode = loc("#mcp-check-mode")
    symptom = loc("#mcp-check-symptom")
    run = loc("#btn-mcp-check")
    status = loc("#mcp-check-status")
    result = loc("#mcp-check-result")
    details = loc("#mcp-check-details")
    expect(loc('[data-settings-pane="mcp"] > details summary')).to_have_text(["用自然语言接入", "手动复制配置"])
    expect(loc("#mcp-include-paths")).to_be_enabled()
    note = loc("#mcp-brief-note")
    expect(note).to_be_visible()
    expect(note).to_contain_text('detail="brief"')
    expect(note).to_contain_text("引用前展开核对原句与出处")
    expect(note).to_contain_text("题录和原刊摘要")
    expect(note).to_contain_text("已有 AI 摘要可另选")
    # The optional reading example must not change the copied connection instructions.
    assert 'detail="brief"' not in loc("#mcp-prompt").input_value()
    original_size = page.viewport_size
    page.set_viewport_size({"width": 408, "height": 800})
    note.scroll_into_view_if_needed()
    assert note.evaluate("n => n.scrollWidth <= n.clientWidth+1 && n.scrollHeight <= n.clientHeight+1")
    if original_size:
        page.set_viewport_size(original_size)
    loc("#mcp-include-paths").check()
    prompt = loc("#mcp-prompt").input_value()
    assert "PAPER_RAG_CONFIG" in prompt
    expect(run).to_be_hidden()
    toggle.press("Enter")
    expect(run).to_be_visible()
    expect(panel).to_contain_text("不代表助手已注册工具")
    expect(mode).to_have_value("read")
    expect(symptom).to_have_value("unknown")
    assert not calls
    library = page.evaluate("document.documentElement.dataset.library")
    assert library

    def start():
        before = len(calls)
        with page.expect_request(url):
            run.click()
        expect(run).to_be_disabled()
        expect(status).to_contain_text("正在本机检查")
        expect(result).to_be_empty()
        run.evaluate("button => button.click()")
        assert len(calls) == before + 1
        request = calls[-1]
        assert request.method == "POST" and request.headers["x-paperrag-library"] == library
        assert request.post_data_json == {"mode": mode.input_value(), "symptom": symptom.input_value()}

    def finish(data):
        with page.expect_response(url) as response:
            pending.pop(0).fulfill(json=data)
        assert response.value.json() == data

    injected = "</textarea><img src=x onerror=alert(1)>"
    sample = {
        "ok": True, "passed": False, "code": "not_found", "summary": "未能检查工具 " + injected,
        "mode": "read", "version": "0.0.1", "tool_count": None, "expected_count": 16,
        "tool_signature": "",
        "checks": [{"key": "config", "label": "配置", "state": "pass", "detail": "已找到"},
                   {"key": "launch", "label": "启动", "state": "fail", "detail": injected},
                   {"key": "list", "label": "列表", "state": "skip", "detail": "a" * 180}],
        "next_steps": ["核对安装位置", "稍后再试 " + injected],
        "copy_text": "合成脱敏结果\n检查未完成", "assistant_prompt": "只核对连接 " + injected,
    }
    start()
    finish(sample)
    expect(run).to_have_text("重试诊断")
    expect(status).to_have_text(sample["summary"])
    expect(result).to_contain_text("核对安装位置")
    expect(details.locator("ul")).to_be_hidden()
    details.locator("summary").click()
    for fragment in ("未取得工具列表", "预期 16 个", "配置（通过）", "启动（未通过）", "列表（未检查）"):
        expect(details).to_contain_text(fragment)
    expect(details).not_to_contain_text("工具标识")
    expect(panel.locator("img")).to_have_count(0)
    for i, (button, key) in enumerate([("#btn-copy-mcp-check", "copy_text"),
                                       ("#btn-copy-mcp-assistant", "assistant_prompt")]):
        expect(details.locator("textarea").nth(i)).to_have_value(sample[key])
        loc(button).click()
        assert page.evaluate("window.lastCopy") == sample[key]
    for width, height in ((1024, 720), (480, 700), (390, 680)):
        page.set_viewport_size({"width": width, "height": height})
        assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        assert details.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    page.set_viewport_size({"width": 1280, "height": 820})
    assert len(calls) == 1

    # Responses from a previous selection must not displace a newer result.
    start()
    symptom.select_option("missing_tools")
    expect(run).to_be_enabled()
    expect(status).to_be_empty()
    mode.select_option("full")
    expect(loc("#mcp-mode")).to_have_value("read")
    expect(loc("#mcp-prompt")).to_have_value(prompt)
    start()
    success = {**sample, "passed": True, "code": "ok", "summary": "本机检查通过",
               "mode": "full", "tool_count": 20, "expected_count": 20, "tool_signature": "123456789abc"}
    pending.reverse()
    finish(success)
    expect(status).to_have_text(success["summary"])
    finish(sample)
    expect(status).to_have_text(success["summary"])
    expect(details).to_contain_text("123456789abc")
    expect(run).to_have_text("重新诊断")
    loc('[data-settings-pane="mcp"] > details').nth(1).locator("summary").click()
    loc("#mcp-mode").select_option("full")
    expect(result).to_be_empty()
    expect(mode).to_have_value("full")
    loc("#mcp-mode").select_option("read")
    expect(mode).to_have_value("read")
    expect(loc("#mcp-prompt")).to_have_value(prompt)

    start()
    toggle.click()
    toggle.click()
    finish(sample)
    expect(status).to_be_empty()
    expect(result).to_be_empty()
    start()
    loc("#btn-modal-close").click()
    loc("#btn-open-settings").click()
    loc('[data-settings-tab="mcp"]').click()
    expect(run).to_be_hidden()
    toggle.click()
    finish(sample)
    expect(result).to_be_empty()
    expect(status).to_be_empty()
    expect(loc("#mcp-include-paths")).not_to_be_checked()
    start()
    pending.pop().abort()
    expect(run).to_have_text("重试诊断")
    expect(status).to_contain_text("未收到有效")
    expect(result).to_be_empty()
    start()
    finish({"ok": False, "error": "synthetic-private"})
    expect(run).to_have_text("重试诊断")
    expect(panel).not_to_contain_text("synthetic-private")
    start()
    busy = "本机正在检查连接，请等待这次检查结束。"
    pending.pop().fulfill(status=409, json={"user_message": busy})
    expect(status).to_have_text(busy)
    assert len(calls) == 8 and not pending and not requests
    page.unroute(url, intercept)
    print("PASS: opt-in MCP diagnosis, safe display and copy, stale results, narrow windows and retry")

    # Use the same button and real local stdio entry point, never a user's MCP client.
    writes = []
    page.on("request", lambda req: writes.append(req.url) if req.method == "POST" else None)
    for permission, issue, n in (("read", "timeout", 16), ("full", "permission", 20)):
        mode.select_option(permission)
        symptom.select_option(issue)
        expect(result).to_be_empty()
        with page.expect_response(url, timeout=30000) as response:
            run.click()
        data = response.value.json()
        assert data["passed"] and data["mode"] == permission, data.get("code")
        assert data["tool_count"] == data["expected_count"] == n
        assert not data["client_registration_checked"] and not data["library_checked"]
        expect(status).to_have_text(data["summary"])
        expect(result).to_contain_text(data["next_steps"][0])
        expect(run).to_have_text("重新诊断")
        details.locator("summary").click()
        expect(details.locator("ul li")).to_have_count(5)
        expect(details).to_contain_text(f"列出 {n} 个工具")
        assert len(data["tool_signature"]) == 12
        expect(details).to_contain_text(data["tool_signature"])
        for button, key in (("#btn-copy-mcp-check", "copy_text"), ("#btn-copy-mcp-assistant", "assistant_prompt")):
            loc(button).click()
            copied = page.evaluate("window.lastCopy")
            assert copied == data[key] and data["tool_signature"] in copied
            assert not any(text in copied for text in (
                str(engine.config.config_path.parent), "PAPER_RAG_CONFIG", "模拟研究资料", "模拟理论文献"))
    loc('[data-settings-tab="clipper"]').click()
    loc('[data-settings-tab="mcp"]').click()
    expect(status).to_be_empty()
    expect(result).to_be_empty()
    assert writes == [url, url] and not requests
    print("PASS: read and full local stdio diagnosis, 16/20 tools, no library reads requested or writes retried")


if __name__ == "__main__":
    main(exercise)
