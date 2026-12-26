"""Local synthetic coverage: gap -> cited evidence -> scoped reread -> second recipient."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from paper_rag.config import set_llm_config
from paper_rag.consistency import scope
from paper_rag.consistency.ledger import Ledger
from paper_rag.privacy.service import Board
from paper_rag.review_core import ReviewCore
from tests.browser_menus import evidence_action, review_action
from tests import browser_research_e2e as harness
from tests.test_privacy import SECRET, Work

messages = []
original = harness.create_app


def fake(**params):
    request = params["messages"]
    messages.append(request)
    body = json.loads(request[1]["content"])
    row = body["rows"][0]
    if "reason_code" in request[0]["content"]:
        return json.dumps(
            {
                "kind": "U",
                "reason_code": "missing_stage",
                "person": "unknown",
                "appointment": "na",
                "event": "unknown",
                "applicability": None,
                "conditions": [
                    {"facet": "stage", "relation": "missing", "refs": ["L", "R", row[0]], "note": "右端缺少阶段说明。"}
                ],
                "conflict": [],
                "reason": "右端还没有明确的时点依据。",
                "gap": ["R", "stage", "search"],
                "main": [body["main"][s][1] for s in ("L", "R")],
                "used": [[row[0], row[-1]]],
            },
            ensure_ascii=False,
        )
    return json.dumps(
        {
            "kind": "U",
            "reason": "右端还没有明确的时点依据。",
            "gap": ["R", "stage", "search"],
            "main": [body["main"][s][1] for s in ("L", "R")],
            "used": [[row[0], row[-1]]],
        },
        ensure_ascii=False,
    )


def server(*args, **kwargs):
    kwargs["llm_transport_override"] = fake
    kwargs["privacy_root_override"] = kwargs["engine"].config.config_path.parent / "vault"
    return original(*args, **kwargs)


def exercise(page, engine, base, _):
    root = engine.config.primary_dir / "default"
    samples = ["石潮码头首次开通在2013年。", "石潮码头第一次开通是在2017年。"]
    for idx, text in enumerate(samples):
        rows = [
            text,
            "当时指的是装运货物的时间。",
            "石潮码头的照片在桌上。",
            "这一段无关。",
            "石潮码头的开通时间没有改变。",
            "本轮严禁出现的虚构段。",
            "我说的开通是允许群众乘船，不算内部调试。",
            "乘客进场口有一个钟。",
            "正式开通的定义是载客。",
        ]
        (root / f"稿{idx}.txt").write_text("\n\n".join(rows), encoding="utf8")
    assert not engine.sync_primary().errors
    ledger = Ledger(ReviewCore(engine))
    c = ledger.open({"project": "default"})
    ctx = {k: c[k] for k in ("space_id", "project", "generation")}
    choices = []
    for f in sorted(c["files"], key=lambda item: item["rel_path"]):
        if not f["rel_path"].startswith("稿"):
            continue
        opts = ledger.handle("units", dict(ctx, **f))
        choices.append(dict(f, units=[i for i in range(opts["total"]) if i != 5], rev=opts["rev"]))
    r = ledger.create(dict(ctx, sources=choices))
    ctx["run_id"] = r["run_id"]
    snap = r["snapshot"]
    ledger.handle(
        "pair", dict(ctx, kind="T", ends=[scope.end(snap, f"S{i + 1}.0", v) for i, v in enumerate(samples)])
    )
    vault = Board(ledger.core, root=engine.config.config_path.parent / "vault")
    private = Work(vault, "default")
    private.ask("add", sources=choices, scan=False)
    for doc in list(private.data["docs"]):
        for i, u in enumerate(private.data["docs"][doc]["units"]):
            if "石潮" in u["text"]:
                private.ask(
                    "edit",
                    doc=doc,
                    unit=i,
                    field="text",
                    kind="person",
                    choice="mask",
                    start=0,
                    stop=2,
                    exact="石潮",
                )
        private.approve(doc)
    private.ask("lock")
    vault.close()
    price = {"model": "test", "provider": "openai_compatible", "base_url": "https://example.test/v1"}
    set_llm_config(engine.config.config_path, **price, api_key="fake")
    page.goto(base, wait_until="domcontentloaded")
    assert page.request.post(
        base + "/api/review/job_price",
        headers={"Origin": base},
        data=dict(price, input=1, output=2, currency="CNY"),
    ).ok
    loc = page.locator

    def click(cmd):
        loc(f'dialog.cx [data-cross="{cmd}"]').first.click()
        page.wait_for_function('!document.querySelector("#cx-main[aria-busy=true]")')
        if loc("#cx-error").is_visible():
            raise AssertionError(loc("#cx-error").inner_text())

    def width(label):
        for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
            page.set_viewport_size({"width": w, "height": h})
            assert page.evaluate(
                """()=>[...document.querySelectorAll('dialog.cx,#cx-main,.cx-form,.cx-grid,#cx-list,#cx-detail,.cx-summary,#cx-permission')].every(e=>e.scrollWidth<=e.clientWidth+1||!e.clientWidth)"""
            )
            if folder := os.environ.get("CROSS_SHOTS"):
                page.screenshot(path=str(Path(folder) / f"{label}-{w}.png"))

    loc("#nav-cleaning").click()
    loc('#review-files [data-file="稿0.txt"]').click()
    review_action(page, "consistency")
    expect(loc("#cx-detail")).to_contain_text("石潮码头")
    loc("#cx-fact-open summary").focus()
    page.keyboard.press("Enter")
    expect(loc("#cx-fact-body")).to_contain_text("本机建议")
    expect(loc("#cx-fact-body")).to_contain_text("原话")
    expect(loc("#cx-fact-body")).to_contain_text("定位这句")
    width("facts")
    click("fact-agent")
    expect(loc("#cx-structured")).to_be_checked()
    assert loc("#cx-semantic-review").count() == 0
    click("pairs")
    click("new-gap")
    loc("#cx-gap-side").select_option("R")
    loc("#cx-gap-note").fill("本机保留说明")
    click("gap")
    expect(loc("#cx-detail")).to_contain_text("本机保留说明")
    width("gap")
    click("seek")
    expect(loc("#cx-side")).to_have_value("S2.0")
    width("seek")
    click("link")
    click("resolve-gap")
    click("satisfy")
    click("target")
    expect(loc("#cx-supplement")).to_have_value("excerpt")
    expect(loc("#cx-structured")).not_to_be_checked()
    loc("#cx-structured").check()
    loc("#cx-client").select_option("api")
    loc("[data-share-ref]").check()
    click("preview")
    expect(loc("#cx-permission")).not_to_contain_text("本机保留说明")
    width("excerpt")
    assert not messages
    click("start")
    expect(loc("#cx-detail")).to_contain_text("查看补查申请", timeout=6500)
    assert len(messages) == 1 and len(json.loads(messages[0][1]["content"])["rows"]) == 1
    width("judgement")
    click("follow")
    expect(loc("#cx-structured")).to_be_checked()
    expect(loc("#cx-structured")).to_be_disabled()
    loc("[data-candidate]").first.check()
    click("preview")
    expect(loc("#cx-permission")).to_contain_text("定向补查")
    assert len(messages) == 1
    click("start")
    expect(loc("#cx-detail")).to_contain_text("复核范围与回执 · 2 次", timeout=6000)
    assert len(messages) == 2
    page.keyboard.press("Escape")
    loc("#nav-evidence").click()
    evidence_action(page, "consistency")
    expect(loc("#cx-detail")).to_contain_text("复核范围与回执 · 2 次")
    loc("#cx-fact-open summary").click()
    expect(loc("#cx-fact-body")).to_contain_text("已核实")
    click("target")
    loc("#cx-structured").check()
    loc("#cx-client").select_option("antigravity")
    expect(loc("#cx-model")).to_have_value("gemini-4-neon-high")
    loc("#cx-client").select_option("api")
    loc("[data-share-ref]").check()
    loc("#cx-supplement").select_option("full")
    click("preview")
    expect(loc("#cx-permission")).to_contain_text("两端完整选段")
    expect(loc("#cx-permission")).not_to_contain_text("严禁出现")
    width("full")
    assert len(messages) == 2
    click("start")
    expect(loc("#cx-detail")).to_contain_text("复核范围与回执 · 3 次", timeout=8000)
    assert len(messages) == 3 and "严禁出现" not in str(messages) and "本机保留说明" not in str(messages)
    click("peer")
    loc("#cx-client").select_option("api")
    loc("#cx-supplement").select_option("full")
    loc("#cx-projected").check()
    loc("#cx-password").fill(SECRET)
    click("preview")
    expect(loc("#cx-permission")).to_contain_text("人物临时")
    expect(loc("#cx-permission")).not_to_contain_text("石潮")
    assert len(messages) == 3
    click("start")
    expect(loc("#cx-detail")).to_contain_text("复核范围与回执 · 4 次", timeout=8500)
    assert len(messages) == 4 and "石潮" not in str(messages[-1]) and SECRET not in str(messages)
    assert all("reason_code" in m[0]["content"] for m in messages[:3])
    click("unlink")
    click("withdraw")
    expect(loc("#cx-detail")).to_contain_text("依据失效")
    print(
        "PASS coverage, both entrances, gap revision, retrieval, exact preview, supplemental and full, four widths"
    )


if __name__ == "__main__":
    with patch.object(harness, "create_app", server):
        harness.main(exercise)
