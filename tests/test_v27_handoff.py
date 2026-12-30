"""Fresh-project handoffs via Studio, locked stdio registration and legacy registration."""

from __future__ import annotations
import json

import pytest

from paper_rag.research import reading
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_v27_compact_delivery import _isolated, _tools, project as project

LIMIT = "最终更正仅指第二期，首期金额不明。"
LONG = "研究者先查阅多条原始材料。" * 49 + LIMIT
SECRET = "不应出现在接续简报中的私人理由"
SOURCES = ["首期先行。", "暂定一期。", "二期增设。", "更正作废。"]


def seed(engine):
    files = []
    for n, word in enumerate(SOURCES):
        f = engine.config.theory_dir / f"原件{n}.txt"
        f.write_text(word, encoding="utf8")
        files.append(f)
    assert not engine.sync_theory().errors
    return files


def offer(call, files, statement=LONG):
    evidence = []
    for n, f in enumerate(files):
        opts = dict(
            kb="theory", relative_path=f.name, edition="original", quote=SOURCES[n]
        )
        result = call("verify_quotes", kb="theory", quotes=[opts])["results"][0]
        assert result["verified"]
        evidence.append(
            dict(
                opts,
                proof=result["proof"],
                revision=result["revision"],
                role="反例" if n == 3 else "支持",
            )
        )
    return dict(
        kind="claim",
        request_id="new",
        data=dict(
            title="考察政策口径",
            statement=statement,
            references=evidence,
            next_step="核对更正时间",
            scope_limit="不推断因果",
        ),
    )


def paged(call, budget=1400, **args):
    pieces = []
    cursor = None
    while True:
        page = call(
            "get_research_brief", view="detail", max_bytes=budget, cursor=cursor, **args
        )
        assert reading.size(page) <= budget and "parts" in page, page
        assert page["offset"] == len(pieces)
        pieces += page["parts"]
        cursor = page["next_cursor"]
        if not cursor:
            break
    return pieces


def recover(pieces, key):
    selected = [part for part in pieces if part["field"] == key]
    if len(selected) == 1 and "value" in selected[0]:
        return selected[0]["value"]
    out = ""
    for part in selected:
        assert part["offset"] == len(out)
        out += part["text"]
    assert len(out) == selected[-1]["length"]
    return out


def test_studio_handoff_versions_and_redaction(library):
    engine, client, _ = library
    files = seed(engine)
    s = Studio(client, engine.config)
    book = s.call("research/create", title="单独授权")["id"]
    writer = connection(client, s, book, evidence="quotes")
    submission = offer(writer, files)
    eid = writer("save_research_entry", **submission)["id"]
    assert writer("save_research_entry", **submission)["repeated"]
    s.call(
        "research/decision",
        entry_id=eid,
        book=book,
        decision="accepted",
        reason=SECRET,
        request_id="accept",
        confirmed=True,
    )
    for access in ("none", "sources", "quotes"):
        call = connection(client, s, book, readonly=True, evidence=access)
        assert not writer("get_research_brief")["authorized"]
        wide = call("get_research_brief", max_bytes=60000)
        (row,) = wide["entries"]
        assert (
            wide["states"] == {"accepted": 1}
            and row["statement"] == LONG
            and row["reference_count"] == 4
        )
        assert len(row["sources"]) == (0 if access == "none" else 4)
        if access != "none":
            assert row["sources"][-1]["role"] == "反例"
        narrow = call("get_research_brief", max_bytes=1350)
        (lead,) = narrow["entries"]
        assert lead["detail_required"] and "statement" not in lead
        pieces = paged(call, entry_id=eid, budget=1024)
        assert recover(pieces, "statement") == LONG
        assert (files[-1].name in str(pieces)) == (access == "quotes")
        for text in (SECRET, *SOURCES):
            assert text not in str(wide) + str(pieces)
        assert (
            call("get_research_brief", view="detail", entry_id="0" * 32).get("ok")
            == False
        )
    old = call("get_research_brief", entry_id=eid, view="detail", max_bytes=1200)[
        "next_cursor"
    ]
    files[-1].write_text("替换。", encoding="utf8")
    assert (
        old
        and call("get_research_brief", view="detail", entry_id=eid, cursor=old)["ok"]
        is False
    )
    changed = call("get_research_brief")["entries"][0]
    assert (
        changed["state"] == "needs_recheck" and changed["sources"][3]["needs_recheck"]
    )
    assert all(not x["needs_recheck"] for x in changed["sources"][:3])
    s.call("research/revoke")
    assert not call("get_research_brief", entry_id=eid, view="detail")["authorized"]


def test_replacement_is_not_a_checkpoint(library):
    engine, client, _ = library
    files = seed(engine)
    s = Studio(client, engine.config)
    book = s.call("research/create", title="替换")["id"]
    author = connection(client, s, book, evidence="quotes")
    offer1 = offer(author, files)
    uid = author("save_research_entry", **offer1)["id"]
    s.call(
        "research/decision",
        book=book,
        entry_id=uid,
        decision="accepted",
        confirmed=True,
        request_id="d1",
    )
    for kind in ("checkpoint", "entity_rule"):
        res = author(
            "save_research_entry",
            kind=kind,
            request_id="offer" + kind,
            supersedes=uid,
            data=dict(title="下一步", statement="核实数字。"),
        )
        assert res.get("ok") is False
    revised = author(
        "save_research_entry",
        **(
            offer1
            | dict(
                request_id="rewrite",
                supersedes=uid,
                data=offer1["data"] | dict(statement=LIMIT),
            )
        ),
    )["id"]
    assert len(author("get_research_brief")["entries"]) == 2
    decision = s.call(
        "research/decision",
        entry_id=revised,
        book=book,
        decision="accepted",
        confirmed=True,
        request_id="d2",
    )
    assert [e["id"] for e in author("get_research_brief")["entries"]] == [revised]
    s.call(
        "research/decision",
        entry_id=revised,
        book=book,
        decision="withdrawn",
        confirmed=True,
        request_id="d3",
        previous=decision["id"],
    )
    assert (
        author("get_research_brief", view="detail", entry_id=revised).get("ok") is False
    )
    assert [e["id"] for e in author("get_research_brief")["entries"]] == [uid]


def test_large_notebook_and_long_entry_recover_losslessly(library):
    engine, client, _ = library
    s = Studio(client, engine.config)
    question = "边界问题？" * 280
    book = s.call(
        "research/create",
        title="标题" * 76,
        question=question,
        works=["甲" * 120 + str(n) for n in range(30)],
    )["id"]
    writer = connection(client, s, book)
    text = ("甲\\“🧭”\n" * 355) + LIMIT
    entry = writer(
        "save_research_entry",
        kind="checkpoint",
        request_id="long",
        data=dict(
            title="进度" * 70,
            statement=text,
            next_step="待核" * 350,
            scope_limit="限定" * 380,
        ),
    )["id"]
    narrow = writer("get_research_brief", max_bytes=1024)
    assert (
        narrow["notebook_detail_required"] and narrow["entries"][0]["detail_required"]
    )
    assert recover(paged(writer, budget=1024), "question") == question
    assert recover(paged(writer, budget=1024, entry_id=entry), "statement") == text


def test_both_registered_connections_for_full_handoff(project, tmp_path, monkeypatch):
    with _isolated(tmp_path) as engine:
        monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "0")
        (engine.config.primary_dir / "Alpha").mkdir()
        files = seed(engine)
        functions = _tools(project)

        def call(tool, **params):
            if not project:
                params["project"] = "Alpha"
            return json.loads(functions[tool](**params))

        entry = call("save_research_entry", **offer(call, files))
        summary = call("get_research_brief", max_bytes=60000)
        (item,) = summary["entries"]
        assert item["statement"] == LONG and item["sources"][-1]["role"] == "反例"
        args = dict(notebook_id=summary["notebook"]["id"], entry_id=entry["id"])
        assert recover(paged(call, budget=1024, **args), "statement") == LONG
        assert (
            call(
                "get_research_brief", view="detail", **dict(args, notebook_id="f" * 32)
            )["ok"]
            is False
        )


@pytest.mark.parametrize("budget", [1024, 1200, 1600])
def test_limits_do_not_leave_an_unqualified_short_claim(library, budget):
    engine, client, _ = library
    files = seed(engine)
    s = Studio(client, engine.config)
    book = s.call("research/create", title="数" * 46)["id"]
    call = connection(client, s, book, evidence="quotes")
    row = offer(call, files, "已完成。")
    row["data"]["scope_limit"] = "须按对象分开核对。" * 80
    row["data"]["references"] = [
        dict(row["data"]["references"][0], role=role)
        for role in ("支持", "反例", "限定", "待核", "背景", "可并存")
    ]
    key = call("save_research_entry", **row)["id"]
    s.call(
        "research/decision",
        book=book,
        entry_id=key,
        decision="accepted",
        confirmed=True,
        request_id="d",
    )
    result = call("get_research_brief", max_bytes=budget)
    assert (
        reading.size(result) <= budget and result["entries"][0]["scope_limit_omitted"]
    )
    assert "statement" not in result["entries"][0] and "detail" in result["next_action"]
    pieces = paged(call, budget=budget, entry_id=key)
    assert recover(pieces, "scope_limit") == row["data"]["scope_limit"]
    assert recover(pieces, "statement") == "已完成。"
    assert [p["number"] for p in pieces if p["field"] == "sources"] == list(range(1, 7))


def test_checkpoint_reference_does_not_count_as_paper_support(library):
    from tests.test_v27_agent_evidence import scenario

    _, client, _ = library
    s, uid, _, _ = scenario(library)
    book = s.call("research/create", title="待办与判断")["id"]
    key = s.call(
        "research/propose",
        book=book,
        kind="checkpoint",
        request_id="r",
        data=dict(
            title="请补访", statement="待回听。", evidence=[dict(id=uid, role="支持")]
        ),
    )["id"]
    s.call(
        "research/decision",
        book=book,
        entry_id=key,
        decision="accepted",
        request_id="h",
        confirmed=True,
    )
    for access in ("sources", "quotes"):
        call = connection(client, s, book, readonly=True, evidence=access)
        item = call("get_research_brief", view="evidence")["evidence"][0]
        assert not item.get("paper_uses") and "支持" not in item["roles"]


def test_duplicate_quote_can_attach_a_verified_selection(library):
    engine, client, _ = library
    path = engine.config.theory_dir / "复述.txt"
    path.write_text("情况相同。情况相同。", encoding="utf8")
    assert not engine.sync_theory().errors
    s = Studio(client, engine.config)
    book = s.call("research/create", title="重句")["id"]
    call = connection(client, s, book, evidence="quotes")
    args = dict(
        kb="theory", relative_path=path.name, edition="original", quote="情况相同。"
    )
    found = call("verify_quotes", kb="theory", quotes=[args])["results"][0]
    choice = found["choices"][1]
    req = dict(**args, revision=found["revision"], selection=choice)
    exact = call("verify_quotes", kb="theory", quotes=[req])["results"][0]
    data = dict(
        title="复核",
        statement="核对第二处。",
        references=[dict(**req, proof=exact["proof"], role="支持")],
    )
    saved = call("save_research_entry", kind="fact", data=data, request_id="r")["id"]
    s.call(
        "research/decision",
        book=book,
        entry_id=saved,
        decision="accepted",
        confirmed=True,
        request_id="dec",
    )
    detail = s.call("research/context", book=book, entry_id=saved, number=1)
    assert detail["start"] == choice["start"] and detail["stop"] == choice["stop"]
    data["references"][0]["selection"] = found["choices"][0]
    assert (
        call("save_research_entry", kind="fact", data=data, request_id="r2")["ok"]
        is False
    )


def test_historical_leads_are_counted_but_not_shared(library):
    from tests.test_v27_import_flow import setup_book, claim
    from tests.test_v27_link_integrity import imported, decide

    _, client, _ = library
    s, book = setup_book(library)
    row = claim()
    row["locators"].append(
        dict(row["locators"][0], quote="旧反例摘要不得披露", role="反例")
    )
    uid = imported(s, book, row)
    decide(s, book, uid)
    for access in ("none", "sources", "quotes"):
        call = connection(client, s, book, readonly=True, evidence=access)
        result = call("get_research_brief")
        entry = result["entries"][0]
        assert entry["historical_lead_count"] == 1 and entry["decision"] == "accepted"
        parts = paged(call, entry_id=uid)
        assert "旧反例摘要" not in str(parts) + str(entry)
        assert ("地方纪要.md" in str(entry)) == (access == "quotes")
        assert ("地方纪要.md" in str(parts)) == (access == "quotes")


def test_reject_cross_work_replacement(library):
    engine, client, _ = library
    files = seed(engine)
    s = Studio(client, engine.config)
    book = s.call("research/create", title="课题", works=["甲", "乙"])["id"]
    call = connection(client, s, book)
    row = offer(call, files)
    row["data"]["work"] = "甲"
    uid = call("save_research_entry", **row)["id"]
    s.call(
        "research/decision",
        book=book,
        entry_id=uid,
        decision="accepted",
        request_id="h",
        confirmed=True,
    )
    row["data"]["work"] = "乙"
    assert (
        call(
            "save_research_entry", **(row | dict(request_id="variant", supersedes=uid))
        )["ok"]
        is False
    )
    row["data"].pop("work")
    assert (
        call("save_research_entry", **(row | dict(request_id="blank", supersedes=uid)))[
            "ok"
        ]
        is False
    )
    assert call("get_research_brief")["entries"][0]["work"] == "甲"


def test_blank_general_project_cannot_fall_back_to_first_folder(tmp_path, monkeypatch):
    with _isolated(tmp_path) as engine:
        monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "0")
        (engine.config.primary_dir / "Alpha").mkdir()
        (engine.config.primary_dir / "Beta").mkdir()
        funcs = _tools(None)
        for tool, args in [
            ("get_research_brief", {}),
            (
                "save_research_entry",
                dict(
                    request_id="ghost",
                    kind="checkpoint",
                    data=dict(title="误写", statement="误写"),
                ),
            ),
            ("audit_manuscript_citations", dict(file_path="bad.md")),
        ]:
            assert json.loads(funcs[tool](project=" ", **args))["ok"] is False
        for name in ("Alpha", "Beta"):
            assert (
                json.loads(funcs["get_research_brief"](project=name))["notebook"]
                is None
            )


def test_client_layout_and_role_recovery_remain_strict_and_idempotent(library):
    eng, client, _ = library
    paths = seed(eng)
    studio = Studio(client, eng.config)
    book = studio.call("research/create", title="说明核对")["id"]
    call = connection(client, studio, book)
    base = offer(call, paths)
    refs = base["data"]["references"]
    query = {k: v for k, v in refs[0].items() if k not in ("proof", "role")}
    src = call(
        "read_document_excerpt", kb="theory", relative_path=query["relative_path"]
    )["source"]
    ok, stale = call(
        "verify_quotes",
        kb="theory",
        quotes=[dict(query, layout=src["layout"]), dict(query, layout="obsolete")],
    )["results"]
    assert ok["verified"] and not stale["verified"] and stale["status"] == "stale"
    refs[0]["layout"] = "obsolete"
    assert call("save_research_entry", **base)["ok"] is False
    refs[0]["layout"] = src["layout"]
    refs[0]["role"] = "support"
    refs[-1]["role"] = "counterevidence"
    invalid = dict(base["data"], references=[dict(refs[0], role="ambiguous_role")])
    args = dict(
        kind="batch",
        request_id="handoff6",
        data={
            "entries": [
                dict(kind="claim", key="one", data=base["data"]),
                dict(kind="claim", key="two", data=invalid),
            ]
        },
    )
    result = call("save_research_entry", **args)
    assert (result["failed"], result["added"]) == (1, 1)
    assert "role" in result["entries"][1]["error"] and "ambiguous_role" not in str(
        result
    )
    assert SOURCES[0] not in str(result)
    refs[0].pop("layout")
    refs[0]["role"] = "支持"
    refs[-1]["role"] = "反例"
    assert call("save_research_entry", **args)["reused"] == 1
    (record,) = studio.call("research/brief", book=book)["entries"]
    assert [r["role"] for r in record["references"]] == ["支持", "支持", "支持", "反例"]
    invalid["references"][0].update(role="counter", proof="invalid")
    assert call("save_research_entry", **args)["failed"] == 1
    invalid["references"][0]["proof"] = refs[0]["proof"]
    assert call("save_research_entry", **args)["added"] == 1
    assert len(studio.call("research/brief", book=book)["entries"]) == 2


def test_returned_sources_cannot_be_submitted_as_verified_references(library):
    eng, client, _ = library
    s = Studio(client, eng.config)
    book = s.call("research/create", title="交接时保留边界")["id"]
    writer = connection(client, s, book)
    draft = dict(
        title="后续任务",
        statement="需要复核。",
        sources=[{"kb": "primary", "role": "支持", "page": 1}],
    )
    bad = writer(
        "save_research_entry", kind="checkpoint", request_id="handoff", data=draft
    )
    assert (
        bad["ok"] is False
        and "sources" in bad["error"]
        and "references" in bad["error"]
    )
    assert not writer("get_research_brief")["entries"]
    draft.pop("sources")
    result = writer(
        "save_research_entry", kind="checkpoint", request_id="handoff", data=draft
    )
    assert result["submitted_as"] == "ai_proposed"
    assert writer("get_research_brief")["entries"][0]["reference_count"] == 0


def test_opt_in_history_never_reinstates_a_decision_or_its_private_reason(library):
    engine, client, _ = library
    studio = Studio(client, engine.config)
    book = studio.call("research/create", title="独立重开")["id"]
    writer = connection(client, studio, book)
    key = writer(
        "save_research_entry",
        kind="checkpoint",
        request_id="old",
        data={"title": "旧计划", "statement": LONG},
    )["id"]
    studio.call(
        "research/decision",
        book=book,
        entry_id=key,
        decision="rejected",
        reason=SECRET,
        confirmed=True,
        request_id="reject",
    )
    new = connection(client, studio, book, readonly=True, evidence="quotes")
    assert not writer("get_research_brief")["authorized"]
    assert new("get_research_brief")["entries"] == []
    assert new("get_research_brief", view="detail", entry_id=key).get("ok") is False
    hist = new("get_research_brief", include_rejected=True, max_bytes=1024)
    (row,) = hist["entries"]
    assert row["history_only"] and row["decision"] == "rejected"
    extra = new(
        "get_research_brief",
        view="detail",
        entry_id=key,
        include_rejected=True,
        max_bytes=1024,
    )
    assert extra["history_only"] and extra["state"] == "rejected"
    parts = paged(new, entry_id=key, include_rejected=True, budget=1024)
    assert recover(parts, "statement") == LONG and SECRET not in str([hist, parts])
    assert new("get_research_brief")["entries"] == []
