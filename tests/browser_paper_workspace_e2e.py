"""Single-claim workflow in an isolated workbench, including a revocable client."""

import os
import re
import secrets
from pathlib import Path

from playwright.sync_api import expect

from tests.browser_research_e2e import main
from tests.test_research_word import sample


def exercise_quote_views(page):
    loc = page.locator
    loc("#paper-audit summary").first.click()
    draft = [
        "所谓“不行”一词。",
        "“情况还得看下次讨论。”",
        "他答：“不行”[1]。",
        "受访者说：“没同意”（访谈编号 A02）。",
        "“" + "s" * 150 + "。”",
        *(f"“第{n}次记录。”" for n in range(10)),
    ]
    loc("#paper-file").set_input_files(dict(
        name="合成稿.md", mimeType="text/markdown", buffer="\n".join(draft).encode(),
    ))
    loc("#paper-compare").click()
    loc("#paper-quotes > summary").press("Enter")
    picker, items = loc("#paper-quote-view"), loc("#paper-quote-rows article")
    expect(picker).to_have_value("priority")
    expect(loc("#paper-quote-count")).to_have_text("1–12 / 14")
    expect(items.nth(0)).to_contain_text("不行")
    expect(items.nth(1)).to_contain_text("没同意")
    expect(loc("#paper-quote-rows")).not_to_contain_text("未查库")
    expect(loc("#paper-quote-hint")).to_contain_text("另有 1 处")
    loc("#paper-next-quote").click()
    expect(items.last).to_contain_text("第9次记录")
    expect(loc("#paper-next-quote")).to_be_disabled()
    picker.select_option("likely")
    expect(items.first).to_contain_text("情况还得看下次讨论")
    expect(loc("#paper-prev-quote")).to_be_disabled()
    picker.select_option("all")
    expect(loc("#paper-quote-count")).to_have_text("1–12 / 15")
    expect(items.first).to_contain_text("未查库")
    expect(items.nth(2)).not_to_contain_text("未查库")
    for width in (446, 940):
        page.set_viewport_size(dict(width=width, height=820))
        page.wait_for_function("""()=>[...document.querySelectorAll(
            '#paper-quotes,#paper-quotes .paper-tools,#paper-quote-rows article'
        )].every(e=>e.scrollWidth<=e.clientWidth+1)""")
    loc("#paper-file").set_input_files(dict(
        name="词语.md", mimeType="text/markdown", buffer="“多元共治”和“先整理、后发展”。".encode(),
    ))
    expect(loc("#paper-quotes")).to_have_count(0)
    loc("#paper-compare").click()
    loc("#paper-quotes > summary").click()
    expect(loc("#paper-quote-count")).to_have_text("此范围暂无引语")
    expect(loc("#paper-quote-hint")).to_contain_text("另有 2 处")
    picker.select_option("all")
    expect(items).to_have_count(2)
    expect(items.last).to_contain_text("先整理、后发展")
    expect(items.last).to_contain_text("未查库")


def exercise(page, engine, base, requests):
    page.goto(base, wait_until="domcontentloaded")
    loc = page.locator
    expect(loc('#primary-project-select option[value="default"]')).to_have_count(1)
    page.locator("#nav-evidence").click()
    expect(loc("#ev-research")).to_be_enabled()
    loc("#ev-more-btn").click()
    loc("#ev-research").click()
    loc("#paper-name").fill("合成询价研究")
    loc("#paper-question").fill("共同议事是否改变审批权？")
    loc("#paper-works").fill("正文\n报告")
    loc("#paper-create").click()
    expect(loc("#paper-book")).to_contain_text("合成询价研究")
    for width, height in [(1360, 900), (1024, 820), (940, 820), (850, 760)]:
        page.set_viewport_size({"width": width, "height": height})
        assert not page.evaluate(
            """()=>[...document.querySelectorAll('.paper-research,.paper-research .ev-dialog-body,.paper-research .paper-tools,.sidebar')].some(el=>el.scrollWidth>el.clientWidth+1)"""
        )
        assert page.evaluate(
            "()=>document.querySelector('#paper-close').getBoundingClientRect().bottom<=innerHeight"
        )
    loc("#paper-audit summary").first.click()
    for key, raw in [("file", sample(first="所有", swap=True)), ("before", sample())]:
        loc("#paper-" + key).set_input_files(
            {
                "name": key + ".docx",
                "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "buffer": raw,
            }
        )
    loc("#paper-compare").click()
    expect(loc("#paper-result")).to_contain_text("范围、否定")
    expect(loc("#paper-result")).not_to_contain_text("私密")
    token = secrets.token_hex(32)

    def req(tool, **args):
        response = page.request.post(
            base + "/api/evidence/research/bridge",
            data={"tool": tool, "project": "default", "args": args, "session": token},
        )
        assert response.ok, response.status
        return response.json()

    first = req("get_research_brief")
    assert not first["authorized"]
    loc("#paper-refresh").click()
    expect(loc("#paper-connection")).to_contain_text(first["connection"])
    loc("#paper-submit").check()
    loc("#paper-share").check()
    loc("#paper-grant").click()
    expect(loc("#paper-message")).to_contain_text("已授权")
    b = req("get_research_brief")
    assert b["can_submit"] and b["manuscript_version"]
    assert req("audit_manuscript_citations", version=b["manuscript_version"])["changes"]
    receipt = req(
        "save_research_entry",
        kind="checkpoint",
        request_id="r1",
        data={"title": "补查审批", "statement": "待补证，不能推断决定权已转移。"},
    )
    assert receipt["submitted_as"] == "ai_proposed"
    loc("#paper-refresh").click()
    expect(loc(".paper-list")).to_contain_text("待核对")
    loc(".paper-list details summary").last.click()
    loc("#paper-reason-0").fill("确认待办")
    loc("#paper-accepted0").click()
    expect(loc(".paper-list")).to_contain_text("已确认")
    assert req("get_research_brief")["entries"][0]["state"] == "accepted"
    loc("#paper-export").click()
    preview=page.get_by_label("交接摘要",exact=True)
    expect(preview).to_have_value(re.compile("已确认.*阶段交接"))
    assert "确认待办" not in preview.input_value()
    loc('dialog[aria-label="导出交接摘要"] [data-dismiss]').click()
    update=req("save_research_entry",kind="checkpoint",request_id="r2",supersedes=receipt["id"],
               data=dict(title="更新交接",statement="待查原件。",scope_limit="只核最近一期。"))
    assert update["submitted_as"]=="ai_proposed"
    loc("#paper-refresh").click()
    expect(loc(".paper-list [data-replacement]")).to_contain_text("补查审批")
    # No supersession until the researcher confirms the new candidate.
    assert len(req("get_research_brief")["entries"])==2
    loc("#paper-review-0 summary").click()
    loc("#paper-accepted0").click()
    expect(loc(".paper-list [data-replacement]")).to_contain_text("已替换")
    assert [e["id"] for e in req("get_research_brief")["entries"]]==[update["id"]]
    loc("#paper-export").click()
    expect(preview).to_be_visible()
    assert "只核最近一期" in preview.input_value() and "补查审批" not in preview.input_value()
    loc('dialog[aria-label="导出交接摘要"] [data-dismiss]').click()
    loc("#paper-access summary").first.click()
    if out := os.getenv("RESEARCH_SHOTS"):
        page.screenshot(path=str(Path(out) / "workspace.png"))
    loc("#paper-stop").click()
    expect(loc("#paper-message")).to_contain_text("已停止")
    assert req("get_research_brief")["authorized"] is False
    exercise_quote_views(page)
    assert not requests
    page.keyboard.press("Escape")
    expect(loc(".paper-research")).to_have_count(0)


if __name__ == "__main__":
    main(exercise)
