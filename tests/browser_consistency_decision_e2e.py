"""Playwright E2E for D2+D3: conditions, jump-back, missing priority, focus-3, and bounded recheck.

Uses isolated synthetic interviews and a local mock LLM transport. No real files or network calls.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from paper_rag.config import set_llm_config
from paper_rag.consistency import scope
from paper_rag.consistency.ledger import Ledger
from paper_rag.review_core import ReviewCore
from tests.browser_menus import evidence_action, review_action
from tests import browser_research_e2e as harness

messages = []
original = harness.create_app


def fake(**params):
    request = params["messages"]
    messages.append(request)
    body = json.loads(request[1]["content"])
    is_recheck = "独立定向复核" in request[0]["content"]
    row = body["rows"][0] if body["rows"] else None
    if not is_recheck:
        # Round 1: definite N without conditions on unrecognized phrasing -> triggers recheck_recommended!
        return json.dumps(
            {
                "kind": "N",
                "reason_code": "compatible_other",
                "person": "na",
                "appointment": "na",
                "event": "na",
                "applicability": None,
                "main": [body["main"]["L"][1], body["main"]["R"][1]],
                "used": [[row[0], row[-1]]] if row else [],
                "conditions": [],
                "reason": "前后屋顶材料变更可以并存",
                "gap": [],
                "conflict": [],
            },
            ensure_ascii=False,
        )
    # Round 2 (independent recheck): disagrees with round 1 -> peer_recheck_disagreement -> U!
    return json.dumps(
        {
            "kind": "C",
            "reason_code": "fact_conflict",
            "person": "na",
            "appointment": "na",
            "event": "na",
            "applicability": None,
            "main": [body["main"]["L"][1], body["main"]["R"][1]],
            "used": [[row[0], row[-1]]] if row else [],
            "conditions": [
                {
                    "facet": "stage",
                    "relation": "counter",
                    "refs": ["L", "R"],
                    "note": "两端对屋顶材料的叙述存在分歧",
                }
            ],
            "reason": "两端对屋顶材料的叙述相反",
            "gap": [],
            "conflict": [],
        },
        ensure_ascii=False,
    )


def server(*args, **kwargs):
    kwargs["llm_transport_override"] = fake
    return original(*args, **kwargs)


def exercise(page, engine, base, _):
    root = engine.config.primary_dir / "default"
    (root / "稿0.txt").write_text(
        "\n\n".join(
            [
                "卢和2016年在松浦镇第一次当站长。",
                "两处是各自任命，我只说他第一次在松浦当站长。",
                "老粮仓屋顶最初铺的是青瓦。",
                "铺青瓦是建仓时候的做法。",
            ]
        ),
        encoding="utf8",
    )
    (root / "稿1.txt").write_text(
        "\n\n".join(
            [
                "卢和2019年在竹屿镇第一次当站长。",
                "我只说第一次在竹屿，没核对是不是同名的另一个人。",
                "老粮仓屋顶后来换成了铁皮瓦。",
                "换铁皮瓦是修缮后的做法。",
            ]
        ),
        encoding="utf8",
    )
    assert not engine.sync_primary().errors
    ledger = Ledger(ReviewCore(engine))
    c = ledger.open({"project": "default"})
    ctx = {k: c[k] for k in ("space_id", "project", "generation")}
    picks = []
    for f in sorted(c["files"], key=lambda item: item["rel_path"]):
        if f["rel_path"] not in ("稿0.txt", "稿1.txt"):
            continue
        opts = ledger.handle("units", dict(ctx, **f))
        picks.append(dict(f, units=list(range(opts["total"])), rev=opts["rev"]))
    r = ledger.create(dict(ctx, sources=picks))
    ctx["run_id"] = r["run_id"]
    snap = r["snapshot"]

    # Pair 1: separate appointments with identity unknown + attached supports.
    p1 = ledger.handle(
        "pair",
        dict(
            ctx,
            kind="T",
            ends=[
                scope.end(snap, "S1.0", "卢和2016年在松浦镇第一次当站长。"),
                scope.end(snap, "S2.0", "卢和2019年在竹屿镇第一次当站长。"),
            ],
        ),
    )["pair_id"]
    ledger.handle(
        "attach",
        dict(
            ctx,
            pair_id=p1,
            basis_revision=0,
            gap_revision=0,
            target="S1.0",
            purpose="event",
            anchor=scope.end(snap, "S1.1", "两处是各自任命，我只说他第一次在松浦当站长。"),
        ),
    )
    ledger.handle(
        "attach",
        dict(
            ctx,
            pair_id=p1,
            basis_revision=1,
            gap_revision=0,
            target="S2.0",
            purpose="identity",
            anchor=scope.end(snap, "S2.1", "我只说第一次在竹屿，没核对是不是同名的另一个人。"),
        ),
    )

    # Pair 2: unrecognized phrasing for focus-3 + bounded independent recheck.
    p2 = ledger.handle(
        "pair",
        dict(
            ctx,
            kind="C",
            ends=[
                scope.end(snap, "S1.2", "老粮仓屋顶最初铺的是青瓦。"),
                scope.end(snap, "S2.2", "老粮仓屋顶后来换成了铁皮瓦。"),
            ],
        ),
    )["pair_id"]

    price = {"model": "test-v3", "provider": "openai_compatible", "base_url": "https://example.test/v1"}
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

    def check_widths(label):
        for w, h in ((1360, 900), (1024, 820), (940, 820), (850, 760)):
            page.set_viewport_size({"width": w, "height": h})
            assert page.evaluate(
                """()=>[...document.querySelectorAll('dialog.cx,#cx-main,.cx-form,.cx-grid,#cx-list,#cx-detail,.cx-summary,#cx-permission')].every(e=>e.scrollWidth<=e.clientWidth+1||!e.clientWidth)"""
            ), f"overflow at {label} {w}x{h}"
            if folder := os.environ.get("CROSS_SHOTS"):
                page.screenshot(path=str(Path(folder) / f"{label}-{w}.png"))

    # 1. Open from Cleaning workbench -> verify Pair 1 conditions, identity-unknown notice, and jump-back.
    loc("#nav-cleaning").click()
    loc('#review-files [data-file="稿0.txt"]').click()
    review_action(page, "consistency")
    loc(f'#cx-list button[data-pair="{p1}"]').click()
    expect(loc(".cx-basis")).to_contain_text("独立任职")
    expect(loc(".cx-basis")).to_contain_text("人物身份尚未确定")
    loc(".cx-basis details summary").filter(has_text="查看可比条件").click()
    expect(loc(".cx-basis")).to_contain_text("任次 · 可分别成立")
    expect(loc(".cx-basis")).to_contain_text("人物 · 尚缺证据")
    # Click jump button on condition evidence -> target support card gets focus & flash class.
    loc('.cx-basis [data-cross="jump-evidence"]').first.click()
    assert page.evaluate('()=>document.querySelectorAll(".cx-flash").length >= 1')
    # Expand "还要查什么" -> priority side R shown.
    loc(".cx-basis details summary").filter(has_text="还要查什么").click()
    expect(loc(".cx-basis")).to_contain_text("优先核查右侧")
    check_widths("d3-conditions")

    # 2. Switch to Pair 2 -> run focus-3 structured reading -> unverified_local + recheck button.
    loc(f'#cx-list button[data-pair="{p2}"]').click()
    click("target")
    loc("#cx-structured").check()
    loc("#cx-client").select_option("api")
    loc("#cx-supplement").select_option("full")
    click("preview")
    expect(loc("#cx-permission")).to_contain_text("两端完整选段")
    assert not messages
    click("start")
    expect(loc("#cx-detail")).to_contain_text("本机未独立核实", timeout=6500)
    expect(loc('#cx-detail [data-cross="recheck"]')).to_be_visible()
    assert len(messages) == 1

    # 3. Trigger bounded independent recheck -> verify no first-round leakage -> disagreement shown!
    click("recheck")
    loc("#cx-client").select_option("api")
    loc("#cx-supplement").select_option("full")
    click("preview")
    expect(loc("#cx-permission")).to_contain_text("独立定向复核")
    expect(loc("#cx-permission")).not_to_contain_text("前后屋顶材料变更可以并存")
    assert len(messages) == 1
    click("start")
    expect(loc("#cx-detail")).to_contain_text("独立复核与首次意见不一致", timeout=6500)
    assert len(messages) == 2
    assert "前后屋顶材料变更可以并存" not in json.dumps(messages[1], ensure_ascii=False)
    loc(".cx-basis details summary").filter(has_text="有分歧的依据").click()
    expect(loc(".cx-basis")).to_contain_text("独立复核结论")
    check_widths("d3-recheck")

    # 4. Close and reopen from Research Evidence entrance -> exact same result shared, promote gated by decision!
    page.keyboard.press("Escape")
    loc("#nav-evidence").click()
    evidence_action(page, "consistency")
    loc(f'#cx-list button[data-pair="{p2}"]').click()
    expect(loc("#cx-detail")).to_contain_text("独立复核与首次意见不一致")
    expect(loc('[data-cross="promote"]')).to_have_count(0)
    print("PASS D2+D3 browser E2E: conditions, jump-back, focus-3, bounded recheck, both entrances, 4 widths")


if __name__ == "__main__":
    with patch.object(harness, "create_app", server):
        harness.main(exercise)
