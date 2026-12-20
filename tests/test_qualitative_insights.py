"""Scoped multi-case suggestions, evidence checking, decisions and migration."""

import hashlib
import json
import zipfile
from copy import deepcopy

import pytest

from paper_rag.config import load_config
from tests.test_backup import archive_path, restore, run
from tests.test_backup import library as library  # noqa: PLC0414
from tests.test_qualitative_ai import Assistant, plan, reply
from tests.test_qualitative_comparison import Fieldwork


def setup(engine, client):
    s = Fieldwork(client, engine.config)
    src = engine.config.primary_dir / "Alpha" / "口述.txt"
    src.write_text("𠮷说，村干部替我交。村干部替我交。\n\n我是自己去的。", "utf8")
    x = s.save(src.name, "𠮷说，村干部替我交。村干部替我交。")
    y = s.save(src.name, "我是自己去的。")
    cases = [s.case("甲组", [x]), s.case("乙组", [y])]
    opts = {
        "items": [x, y],
        "cases": cases,
        "goals": ["concept", "compare", "counter"],
        "claim": "所有人都由干部代交",
    }
    return s, src, opts


def insights():
    a = {
        "unit": "U1",
        "role": "支持",
        "case": "C1",
        "quote": "村干部替我交",
        "start": 3,
    }
    b = {"unit": "U2", "role": "反例", "case": "C2", "whole": True}
    return [
        {
            "kind": "concept",
            "title": "主体差异",
            "statement": "有代交和自交。",
            "limit": "需核对原因。",
            "refs": [a, b],
        },
        {
            "kind": "compare",
            "title": "办事方式",
            "statement": "两地并不相同。",
            "limit": "可能是事项不同。",
            "refs": [a, b],
        },
        {
            "kind": "counter",
            "title": "反例",
            "statement": "乙有自交。",
            "limit": "不能估算比例。",
            "refs": [b],
        },
    ]


def setup_task(s, opts):
    a = Assistant(s)
    v = plan(s, **opts)
    grant = a.bind(v)
    assert grant.get("goals") == v.get("goals")
    a.tool("submit_analysis_batch", **reply(a.tool("get_analysis_batch")))
    return a


def test_reject_bad_references_and_atomic_finish(library):
    e, c, _ = library
    s, _src, opts = setup(e, c)
    a = setup_task(s, opts)
    assert a.request("finish_analysis_task").status_code == 409
    for mode in (
        "case",
        "invent",
        "whole",
        "duplicate",
        "cross",
        "counter",
        "decision",
        "goal",
        "omitted",
        "repeat",
        "boundary",
    ):
        data = deepcopy(insights())
        if mode == "case":
            data[1]["refs"][1]["case"] = "C1"
        if mode == "invent":
            data[0]["refs"][0]["quote"] = "非原话"
        if mode == "whole":
            data[0]["refs"][0]["whole"] = True
        if mode == "duplicate":
            data.append(data[-1])
        if mode == "cross":
            data[1]["refs"] = data[1]["refs"][:1]
        if mode == "counter":
            data[2]["refs"][0]["role"] = "支持"
        if mode == "decision":
            data[-1]["accepted"] = True
        if mode == "goal":
            data[0]["kind"] = "extra"
        if mode == "omitted":
            data.pop()
        if mode == "repeat":
            data[0]["refs"][0].pop("start")
        if mode == "boundary":
            data[1]["limit"] = ""
        r = a.request("finish_analysis_task", insights=data)
        assert r.status_code == 409, (mode, r.text)
        assert not a.detail()["insights"] and a.detail()["active"]
    assert a.tool("finish_analysis_task", insights=insights())["insights"] == 3
    assert not a.detail()["active"] and not s.catalog()["notes"]
    assert s.rows()["total"] == 2


def test_no_unrequested_or_single_case_claims(library):
    e, c, _ = library
    s, _src, options = setup(e, c)
    for key, value in (
        ("cases", options["cases"][:1]),
        ("items", options["items"][:1]),
        ("claim", ""),
    ):
        r = s.request(
            "qa/ai/preview",
            recipient="测评",
            question="比较",
            **{**options, key: value},
        )
        assert r.status_code == 409
    a = setup_task(s, {"items": options["items"]})
    assert a.request("finish_analysis_task", insights=insights()).status_code == 409
    assert a.tool("finish_analysis_task")["finished"]
    a = setup_task(s, {"items": options["items"], "goals": ["concept"]})
    missing = [
        {
            "kind": "concept",
            "title": "无共同主题",
            "statement": "材料仍不足",
            "limit": "再访谈",
            "insufficient": True,
            "refs": [],
        }
    ]
    assert a.tool("finish_analysis_task", insights=missing)["insights"] == 1
    params = {"task": a.task, "ordinal": 1, "decision_rev": 0, "confirmed": True}
    assert (
        s.request(
            "qa/ai/insight-decide",
            **params,
            decision="accept",
            title="不能",
            body="不可",
        ).status_code
        == 409
    )
    s.call("qa/ai/insight-decide", **params, decision="checked")
    assert not s.catalog()["notes"]


@pytest.mark.parametrize("light", [True, False])
def test_review_note_and_recovery(library, light):
    e, c, _ = library
    s, _src, opts = setup(e, c)
    a = setup_task(s, opts)
    a.tool("finish_analysis_task", insights=insights())
    check = s.call("qa/ai/insight-view", task=a.task, ordinal=2)
    assert [x["case_name"] for x in check["sources"]] == ["甲组", "乙组"]
    args = {
        "task": a.task,
        "ordinal": 2,
        "decision_rev": 0,
        "decision": "accept",
        "title": "人工标题",
        "body": "仅限这两段",
        "confirmed": True,
    }
    saved = s.call("qa/ai/insight-decide", **args)
    assert s.request("qa/ai/insight-decide", **args).status_code == 409
    assert s.rows()["total"] == 3 and s.matrix()["counts"]["marks"] == 0
    assert set(s.record("note", saved["note"])["cases"]) == set(opts["cases"])
    assert s.call("qa/item", id=saved["items"][0])["item"]["exact"] == "村干部替我交"
    assert a.detail()["insights"][1]["title"] == "办事方式"
    assert "人工标题" not in str(s.call("output/preview"))
    archive = run(c, "create", light=light)
    assert archive["format"] == "PaperRAG/7" and restore(c, archive)["switched"]
    t = Fieldwork(c, load_config(e.config.config_path))
    row = t.call("qa/ai/detail", task=a.task)
    assert (
        not row["active"]
        and row["insights"][1]["history"][0]["details"]["title"] == "人工标题"
    )
    t.call(
        "qa/ai/insight-decide",
        task=a.task,
        ordinal=2,
        decision_rev=1,
        decision="revoke",
        confirmed=True,
    )
    assert t.record("note", saved["note"])["archived"] and t.rows()["total"] == 3
    path = archive_path(archive)
    with zipfile.ZipFile(path) as z:
        files = {k: z.read(k) for k in z.namelist()}
    name = "records/studio/qa_insights"
    raw = files[name].replace("主体差异".encode(), "偷换".encode())
    assert raw != files[name]
    files[name] = raw
    manifest = json.loads(files["manifest.json"])
    manifest["hashes"][name] = hashlib.sha256(raw).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(path, "w") as z:
        for name, raw in files.items():
            z.writestr(name, raw)
    run(c, "inspect", 400, name=archive["name"])


def test_stale_sources_and_review_revisions(library):
    e, c, _ = library
    s, src, opts = setup(e, c)
    a = setup_task(s, opts)
    a.tool("finish_analysis_task", insights=insights())
    args = {
        "task": a.task,
        "decision_rev": 0,
        "decision": "accept",
        "title": "编辑",
        "body": "判断",
        "confirmed": True,
    }
    saved = s.call("qa/ai/insight-decide", ordinal=1, **args)
    s.write("note", **dict(s.record("note", saved["note"]), body="后续人工修订"))
    assert (
        s.request(
            "qa/ai/insight-decide",
            task=a.task,
            ordinal=1,
            decision_rev=1,
            decision="revoke",
            confirmed=True,
        ).status_code
        == 409
    )
    src.write_text("原件已换", "utf8")
    assert s.request("qa/ai/insight-view", task=a.task, ordinal=2).status_code == 409
    assert s.request("qa/ai/insight-decide", ordinal=2, **args).status_code == 409
    assert len(s.catalog()["notes"]) == 1
    (e.config.primary_dir / "Beta").mkdir()
    t = Fieldwork(c, e.config, "Beta")
    assert t.request("qa/ai/insight-view", task=a.task, ordinal=2).status_code == 409
    assert t.request("qa/ai/insight-decide", ordinal=2, **args).status_code == 409


def test_handover_excludes_earlier_turn(library):
    e, c, _ = library
    s = Fieldwork(c, e.config)
    doc = e.config.primary_dir / "Alpha" / "九条.txt"
    doc.write_text("\n\n".join(f"第{n}个回答。" for n in range(9)), "utf8")
    items = [s.save(doc.name, f"第{n}个回答。") for n in range(9)]
    a = Assistant(s)
    a.bind(plan(s, items=items, goals=["counter"], claim="命题"))
    a.tool("submit_analysis_batch", **reply(a.tool("get_analysis_batch")))
    b = Assistant(s)
    b.bind(plan(s, task=a.task, recipient="新轮"))
    b.tool("submit_analysis_batch", **reply(b.tool("get_analysis_batch")))
    item = insights()[-1]
    item["refs"] = [{"unit": "U1", "role": "反例", "whole": True}]
    assert b.request("finish_analysis_task", insights=[item]).status_code == 409
    item["refs"][0]["unit"] = "U9"
    assert b.tool("finish_analysis_task", insights=[item])["finished"]


def test_guide_keeps_evaluation_boundaries():
    from pathlib import Path

    from scripts.pack_macos_lite import README_MAC_FULL_TXT, README_MAC_TEST_TXT

    root = Path(__file__).resolve().parents[1]
    web = root / "src/paper_rag/web"
    docs = [
        "README.md",
        "USAGE.md",
        "安装与体验指南.md",
        ".github/workflows/release.yml",
        "docs/CHANGELOG_2026-12-20_v2.3.0.md",
    ]
    for text in (
        README_MAC_FULL_TXT,
        README_MAC_TEST_TXT,
        (web / "analysis.js").read_text("utf8"),
        *((root / p).read_text("utf8") for p in docs),
    ):
        for term in ("概念归纳", "跨案例解释", "反例发现"):
            assert term in text, term
    assert "复查未引用片段" in (web / "insights.js").read_text("utf8")
