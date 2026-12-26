"""One isolated fieldwork study. A real browser and MCP subprocess, scripted replies."""

from __future__ import annotations

import io
import json
import os
import wave
from pathlib import Path
from unittest.mock import patch

import httpx
from docx import Document
from playwright.sync_api import expect

from paper_rag.config import load_config
from paper_rag.review_core import ReviewCore
from tests.browser_menus import monitor_audio_transfers, review_action, select_panel
from tests.browser_analysis_e2e import agent
from tests.browser_research_e2e import main
from tests.test_backup import restore, run
from tests.test_qualitative_ai import reply
from tests.test_qualitative_arguments import assertion
from tests.test_qualitative_comparison import Fieldwork
from tests.test_qualitative_explore import draw, execute, link, request
from tests.test_qualitative_findings import freeze, preview, process, render
from tests.test_review_pipeline import post

A = "青河村一九年设点。干部代办，我没再去。"
B = "南村二〇年三月才设点。干部代办后，补件还得我再跑。"
WIDE = ((1360, 900), (1024, 820), (940, 820), (850, 760))


def safe(page, name):
    for w, h in WIDE:
        page.set_viewport_size({"width": w, "height": h})
        issues = page.evaluate(
            """()=>[...document.querySelectorAll('#qa-workbench,.qa-panels,.qc-nav,.qc-host,.qc-main,.ev-dialog[open],.ev-dialog-body,.ev-dialog[open] footer,.qw-actions,.qw-step,.qc-evidence,.qw-pager')].filter(e=>e.clientWidth>0&&(e.scrollWidth>e.clientWidth+1||e.matches('footer')&&e.getBoundingClientRect().bottom>innerHeight+1)).map(e=>e.className||e.id)"""
        )
        assert not issues, (name, w, issues)
        if where := os.getenv("QA_SHOTS"):
            page.screenshot(
                path=str(Path(where) / f"closing-{name}-{w}.png"), animations="disabled"
            )


def clean(page, engine, base):
    root = engine.config.primary_dir / "default"
    a, b = root / "01 访谈甲.txt", root / "02 访谈乙.md"
    a.write_text(
        "说话人 1 00:00:01\n材料是怎么送的？\n说话人 2 00:00:05\n"
        + A.replace("河", "何"),
        "utf8",
    )
    b.write_text(
        "说话人 1 00:00:01\n有了代办就不用再跑了吗？\n说话人 2 00:00:03\n" + B, "utf8"
    )
    originals = {p: p.read_bytes() for p in (a, b)}
    assert not engine.sync_primary().errors
    loc = page.locator
    page.goto(base, wait_until="domcontentloaded")
    loc("#nav-cleaning").click()
    loc(f'#review-files [data-file="{a.name}"]').click()
    expect(loc(".rv-turn")).to_have_count(2)
    loc("#review-glossary").click()
    loc("#review-canonical").fill("青河村")
    loc("#review-alias").fill("青何村")
    loc("#review-term-kind").select_option("地名")
    loc("#review-reason").fill("合成公示中的村名")
    loc("#review-term-save").click()
    expect(loc(".rv-terms")).to_contain_text("青河村")
    page.keyboard.press("Escape")
    review_action(page, "start")
    loc("[name=review-method][value=local]").check()
    loc("#review-preview").click()
    expect(loc(".rv-diff")).to_contain_text("青河村")
    wav = engine.config.config_path.parent / "模拟回听.wav"
    with wave.open(str(wav), "wb") as w:
        w.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        w.writeframes(bytes([128]) * 8000 * 14)
    loc("#review-audio-file").set_input_files(wav)
    loc(".rv-turn [data-play]").nth(1).click()
    page.wait_for_function(
        """()=>{const a=document.querySelector('#review-audio');return a.src.startsWith('blob:')&&!a.paused&&a.currentTime>5&&a.currentTime<9;}"""
    )
    loc("#review-play").click()
    loc("#review-queue [data-decision=approved]").click()
    loc("[data-view-mode=corrected]").click()
    expect(loc(".rv-body").nth(1)).to_contain_text(A)
    loc("#review-confirm").click()
    loc("dialog.action-dialog").get_by_text("确认使用校对稿").click()
    expect(loc("#review-confirm")).to_have_text("退回原稿")
    published = ReviewCore(engine).published("default", a.name)
    print(
        "PASS local correction, synthetic WAV seek and manual publication", flush=True
    )
    return a, b, originals, published


def exercise(page, engine, base, requests):
    bindings, uploads = monitor_audio_transfers(page, base)
    a, b, originals, pub = clean(page, engine, base)
    sandbox = engine.config.config_path.parent / "synthetic-backup"
    with (
        patch("paper_rag.backup.default_folder", return_value=sandbox),
        httpx.Client(
            base_url=base, headers={"Origin": base}, trust_env=False, timeout=30
        ) as client,
    ):
        s = Fieldwork(client, engine.config, "default")
        i = s.save(
            a.name,
            A,
            edition="confirmed",
            review_version=pub["version"],
            memo="不授权给助手的私密笔记",
        )
        j = s.save(b.name, B, edition="original")
        parent = s.create("办事成本")
        code = s.create("干部代办", parent)
        fewer = s.create("本人少跑", parent)
        supplement = s.create("本人补件", parent)
        loc = page.locator

        def q(name):
            return loc(f'[data-qa="{name}"]:visible').last

        def tab(name):
            select_panel(page, name)

        def field(name):
            return loc(f'.qc-dialog[open] [name="{name}"]').last

        def confirm():
            loc("dialog.action-dialog [value=ok]").click()

        def open_study():
            loc("#nav-evidence").click()
            loc("#ev-qa").click()
            expect(loc("#qa-list .qa-entry")).to_have_count(2)

        open_study()
        q("steps").click()
        safe(page, "steps")
        q("step-coding").click()
        expect(loc(".ev-dialog")).to_have_count(0)
        loc(".qc-nav button").first.focus()
        page.keyboard.press("End")
        expect(loc("#qc-more-btn")).to_be_focused()
        page.keyboard.press("Enter")
        expect(loc("#qc-more-menu")).to_be_visible()
        page.keyboard.press("Escape")
        expect(loc("#qc-more-menu")).to_be_hidden()
        expect(loc("#qc-more-btn")).to_be_focused()
        page.keyboard.press("Home")
        page.keyboard.press("ArrowRight")
        expect(loc('[data-panel="case"]')).to_be_focused()
        safe(page, "home")
        loc("#qa-list .qa-entry").filter(has_text=A).click()
        expect(loc(".qa-quote")).to_have_text(A)
        if not q("next-item").is_enabled():
            page.keyboard.press("Escape")
            loc("#qa-list .qa-entry").first.click()
        first = loc(".qa-quote").text_content()

        def select(label):
            loc(".qa-choices label").filter(has_text=label).locator("input").check()

        select("干部代办")
        select("本人少跑" if first == A else "本人补件")
        q("assign-next").click()
        expect(loc(".qa-quote")).to_have_text(B if first == A else A)
        q("repeat").click()
        expect(loc(".qa-choices input:checked")).to_have_count(2)
        loc(".qa-choices label").filter(
            has_text="本人少跑" if first == A else "本人补件"
        ).locator("input").uncheck()
        select("本人补件" if first == A else "本人少跑")
        safe(page, "code")
        q("assign").click()
        expect(loc(".qa-dialog[open]")).to_have_count(0)
        assert s.code(parent)["count"] == 2 and s.code(code)["count"] == 2
        assert A not in page.evaluate("JSON.stringify(sessionStorage)")
        page.reload(wait_until="domcontentloaded")
        open_study()
        q("continue").click()
        expect(loc(".qa-quote")).to_have_text(B if first == A else A)
        page.keyboard.press("Escape")
        tab("case")
        for idx, name in enumerate(["青河村", "南村"]):
            q("new-record").click()
            field("name").fill(name)
            q("add-attr").click()
            field("attr-name").fill("设点环节")
            field("attr-value").fill(["代收", "补件"][idx])
            field("basis").fill("发言人自述")
            loc(".qc-pick-row input").nth(idx).check()
            q("save-record").click()
            expect(loc(".qc-main h2")).to_have_text(name)
        tab("matrix")
        expect(loc(".qc-totals")).to_contain_text("2 条摘录 · 2 份资料 · 4 次赋码")
        loc('[data-cell][aria-label^="南村 · 办事成本"]').click()
        expect(loc(".qc-evidence")).to_contain_text(B)
        q("summarize-0").click()
        field("body").fill("代收后仍需本人补件。")
        q("save-summary").click()
        expect(loc(".qc-evidence")).to_contain_text("代收后仍需本人补件")
        safe(page, "cell")
        print(
            "PASS continuous manual coding, resume, cases, matrix and drill", flush=True
        )
        tab("ai")
        q("help").click()
        config = json.loads(field("mcp").input_value())["mcpServers"][
            "paper-rag-qualitative"
        ]
        page.keyboard.press("Escape")
        with agent(config) as ask:
            connection = ask("claim_analysis_task")["connection_code"]
            q("new-record").click()
            field("question").fill("代办是否免去本人往返？")
            field("recipient").fill("隔离测试客户端")
            for g in ("counter", "concept", "compare"):
                loc(f'[name="goals"][value="{g}"]').check()
            field("claim").fill("有代办就不需要本人再跑")
            q("select-items").click()
            for el in loc('[name="cases"]').all():
                el.check()
            q("preview-task").click()
            expect(loc(".qc-dialog[open]").last).to_contain_text("不会自动换成脱敏副本")
            field("connection").fill(connection)
            q("grant").click()
            expect(q("stop")).to_be_visible()
            task = ask("claim_analysis_task")["task"]
            batch = ask("get_analysis_batch", task=task)
            assert "私密笔记" not in str(batch)
            assert {u["text"] for u in batch["units"]} == {A, B}
            t = batch["units"][0]["text"]
            pos = t.index("干部代办")
            payload = reply(
                batch,
                [
                    {
                        "start": pos,
                        "stop": pos + 4,
                        "quote": "干部代办",
                        "reason": "指明代理主体",
                        "countercheck": "还需核实后续环节",
                        "new": {"name": "代办主体", "definition": "经办者身份"},
                    }
                ],
            )
            payload["units"][1].update(outcome="uncertain", reason="代理覆盖范围待核实")
            assert ask("submit_analysis_batch", task=task, **payload)["accepted"]
            refs = {
                z["text"]: {
                    "unit": z["unit"],
                    "role": "支持",
                    "case": z["cases"][0][0],
                    "whole": True,
                }
                for z in batch["units"]
            }
            rows = [
                {
                    "kind": k,
                    "title": title,
                    "statement": why,
                    "limit": "仅限此次两份自述",
                    "refs": rr,
                }
                for k, title, why, rr in [
                    ("concept", "环节替代", "区分首次代收与补件", [refs[A], refs[B]]),
                    (
                        "compare",
                        "两村代办边界",
                        "青河村自述未再去，南村仍需补件",
                        [refs[A], refs[B]],
                    ),
                    (
                        "counter",
                        "补件反例",
                        "有人仍要往返",
                        [dict(refs[B], role="反例")],
                    ),
                ]
            ]
            assert ask("finish_analysis_task", task=task, insights=rows)["finished"]
            expect(loc(".qai-result")).to_have_count(3, timeout=12000)
            assert not any(x["name"] == "代办主体" for x in s.book()["codes"])
            loc("[data-review]").first.click()
            expect(loc("dialog[open] .qai-local")).to_contain_text(t)
            q("next-review").focus()
            page.keyboard.press("Alt+ArrowDown")
            expect(loc("dialog[open] .qai-local")).to_contain_text(
                batch["units"][1]["text"]
            )
            q("prior-review").click()
            field("advance").check()
            safe(page, "review")
            q("approve").click()
            confirm()
            expect(loc("dialog[open] .qai-local")).to_contain_text(
                batch["units"][1]["text"]
            )
            q("reject").click()
            expect(loc('[data-review="1"]')).to_contain_text("已退回")
            loc('.qai-synthesis [name="kind"]').select_option("compare")
            loc("[data-insight]").click()
            expect(loc(".qai-support mark")).to_have_count(2)
            q("accept-insight").click()
            confirm()
            expect(loc("[data-note]")).to_be_visible()
            loc("[data-note]").click()
            expect(loc(".qc-main .qc-quote")).to_have_count(2)
        print(
            "PASS scoped MCP, actual receipts, human coding and cross-case memo",
            flush=True,
        )
        finish(s, client, engine, i, j, code, fewer, supplement, pub, a, b, originals)
    assert len(bindings) == 1 and not uploads and not requests


def finish(s, client, engine, i, j, code, fewer, supplement, pub, a, b, originals):
    question = "按条形图比较青河村、南村同时出现“干部代办”和“本人补件”的资料数"
    plan = request(s, question)
    assert (
        plan["query"]["columns"] == [code]
        and plan["query"]["filters"]["intersect"] == supplement
    )
    result = execute(s, plan)
    assert result["counts"]["items"] == 1
    cases = {x["name"]: x["id"] for x in s.catalog()["cases"]}
    events = []
    for k, name, start, when in [
        (i, "青河村", "2019", "一九年"),
        (j, "南村", "2020-03", "二〇年三月"),
    ]:
        e = s.write(
            "process-save",
            kind="event",
            title=name + "设点",
            cases=[cases[name]],
            claims=[{"id": k, "start": start, "when": when}],
        )["id"]
        assert process(s, e)["time"]["label"] == start
        events.append(e)
    group = s.write(
        "process-save",
        kind="contest",
        title="代办为何仍需本人出行",
        cases=list(cases.values()),
        alternatives=[
            {
                "title": "仅替代收件",
                "mechanism": "代交不含补件",
                "decision": "暂予保留",
                "gap": "核查台账",
                "events": events,
                "evidence": [{"id": i, "role": "支持"}, {"id": j, "role": "限定"}],
            },
            {
                "title": "全程代办",
                "prediction": "无需再跑",
                "evidence": [{"id": j, "role": "反例"}],
            },
        ],
    )["id"]
    argument = assertion(
        s,
        {
            "text": "有代办就不需要本人再跑",
            "decision": "存在反例",
            "why": "南村当事人明确说仍要补件",
            "refs": [
                {"id": i, "role": "支持", "reason": "本人未再去"},
                {"id": j, "role": "直接反例", "reason": "仍有补件出行"},
            ],
        },
    )
    graph = draw(
        s,
        [
            link("code:" + code, "code:" + fewer, i),
            link("code:" + code, "code:" + supplement, j, "相关"),
        ],
    )
    notes = [n["id"] for n in s.catalog()["notes"] if not n["cell"]]
    assert notes
    view = preview(
        s,
        matrix=True,
        notes=notes,
        process=[*events, group],
        diagrams=[graph["id"]],
        arguments=[argument["id"]],
        quotes=True,
        names=True,
        summaries=True,
    )
    for fmt in ("md", "docx", "csv"):
        content = render(s, view, fmt)
        assert content.is_success, (fmt, content.text[:180])
        text = (
            "\n".join(p.text for p in Document(io.BytesIO(content.content)).paragraphs)
            if fmt == "docx"
            else content.content.decode("utf-8-sig")
        )
        assert (
            "反例" in text
            and "补件" in text
            and "私密笔记" not in text
            and "青何村" not in text
        ), (fmt, text[:250])
    snap = freeze(s, view)
    assert s.write("results-preview", snapshot_id=snap)["comparison"]["same"]
    assert all(p.read_bytes() == originals[p] for p in (a, b))
    print(
        "PASS intersection, timeline, rivals, falsification, diagram, MD/DOCX/CSV, snapshot",
        flush=True,
    )
    archive = run(client, "create", light=False)
    assert Path(archive["directory"]).parent == engine.config.config_path.parent
    post(
        client,
        "unconfirm",
        {"project": "default", "rel_path": a.name, "version": pub["source_version"]},
    )
    assert not s.write("results-preview", snapshot_id=snap)["ticket"]
    assert not render(s, view).is_success
    assert restore(client, archive)["switched"]
    t = Fieldwork(client, load_config(engine.config.config_path), "default")
    assert t.write("results-preview", snapshot_id=snap)["comparison"]["same"]
    assert all(p.read_bytes() == originals[p] for p in (a, b))
    print(
        "PASS publication withdrawal, stale export blocked, full backup revalidation",
        flush=True,
    )


if __name__ == "__main__":
    main(exercise)
