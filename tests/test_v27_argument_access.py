"""Synthetic cross-paragraph reports. Sharing a diff alone does not authorize context."""

from __future__ import annotations

import json
import pytest
from paper_rag import mcp_server
from tests.test_backup import library as library
from tests.test_evidence_workbench import Studio
from tests.test_research_notebook import connection
from tests.test_v27_revision import doc

TOOL = "audit_manuscript_citations"
FOCUS = "本文认为晚班延时使所有家庭均能及时就餐。"
TOPIC = ["晚班延时=闭餐调整"]
CHAPTER = "## 私密乡季节观察"
NOTE = "然而闭餐调整后只有部分农户能够到场，私密乡仍有晚归者。"
BASE = f"# 主要发现\n{FOCUS}\n{CHAPTER}\n{NOTE}"
AFTER = f"# 主要发现\n{FOCUS}\n{CHAPTER}\n闭餐调整延长了用餐时间。"


def study(client, engine):
    s = Studio(client, engine.config)
    book = s.call("research/create", title="跨段合成核稿")["id"]
    return s, book


def test_opt_in_context_and_expiry(library):
    engine, client, _ = library
    s, book = study(client, engine)
    args = dict(
        book=book, document=doc(AFTER), baseline=doc(BASE), aliases=TOPIC, focus=FOCUS, mask=["私密乡"]
    )
    result = s.call("research/audit", **args)
    assert result["argument_summary"]["claims"] >= 1
    link = result["argument"][0]
    assert link["focused"] and "指定关联词" in link["reasons"]
    assert "反例移除或改写" in link["flags"]
    assert link["related"]["before"]["paragraphs"] == [4]
    assert "私密乡" not in str(result) and "〔已遮蔽〕" in str(link)
    assert result["argument"][0]["status"] == "待作者判断"
    version = result["version"]
    for grant in ({}, {"share_argument": "yes"}):
        call = connection(client, s, book, readonly=True, manuscript=version, **grant)
        assert not call("get_research_brief")["can_read_argument"]
        assert not call(TOOL, version=version, section="argument")["ok"]
        for section in ("revision", "quotes", "bindings", "changes", "affected"):
            response = call(TOOL, version=version, section=section)
            assert section in response and "argument" not in response
            assert "argument_summary" not in response and FOCUS not in str(response)
    read = connection(client, s, book, readonly=True, manuscript=version, share_argument=True)
    assert read("get_research_brief")["can_read_argument"]
    got = read(TOOL, version=version, section="argument")
    assert got["argument"] == result["argument"] and "私密乡" not in str(got)
    assert "aliases" not in got and not s.call("research/brief", book=book)["entries"]
    replacement = s.call("research/audit", **(args | dict(aliases=[])))
    assert replacement["version"] != version
    assert not read(TOOL, version=version, section="argument")["ok"]
    fresh = connection(
        client, s, book, readonly=True, manuscript=replacement["version"], share_argument=True
    )
    s.call("research/revoke")
    assert not fresh(TOOL, version=replacement["version"], section="argument").get("argument")


@pytest.mark.parametrize(
    "groups",
    [
        ["="],
        ["a"],
        ["参与="],
        ["代号"] * 31,
        ["代号" * 40],
        [3],
        ["甲地=乙地=丙地=丁地=戊地=己地=庚地=辛地=壬地"],
    ],
)
def test_invalid_optional_terms(library, groups):
    engine, client, _ = library
    s, book = study(client, engine)
    assert not s.request("research/audit", book=book, document=doc(BASE), aliases=groups).is_success


def test_grants_are_scoped_even_for_identical_manuscripts(library):
    engine, client, _ = library
    s, book = study(client, engine)
    args = dict(document=doc(BASE), aliases=TOPIC, focus=FOCUS)
    x = s.call("research/audit", book=book, **args)
    assert x["argument"] and not x["baseline"]
    other = s.call("research/create", title="另一研究本")["id"]
    y = s.call("research/audit", book=other, **args)
    call = connection(client, s, book, manuscript=x["version"], share_argument=True)
    assert x["version"] != y["version"]
    assert not call(TOOL, version=y["version"], section="argument")["ok"]
    assert call(TOOL, version=x["version"], section="argument")["argument"] == x["argument"]


def test_brief_and_direct_page_boundaries(library, tmp_path, monkeypatch):
    engine, _, _ = library
    monkeypatch.setattr(mcp_server, "_engine", engine)
    monkeypatch.setattr(mcp_server, "_review_bundle", None)
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    core = "\n".join([FOCUS] + [f"## 第{i}节\n然而闭餐调整后仍有第{i}组只完成部分登记。" for i in range(7)])
    path = tmp_path / "核查.md"
    path.write_text(core, "utf8")
    try:
        for project in (None, "Alpha"):
            fn = next(
                t.fn for t in mcp_server.create_server(project)._tool_manager.list_tools() if t.name == TOOL
            )
            params = dict(
                file_path=str(path), aliases=TOPIC, focus=FOCUS, section="argument", max_bytes=2000
            )
            if not project:
                params["project"] = "Alpha"
            rows = []
            while True:
                raw = fn(**params)
                assert len(raw.encode()) <= 2000
                data = json.loads(raw)
                assert data["offset"] == len(rows) and "quotes" not in data
                rows += data["argument"]
                if not data["next_cursor"]:
                    break
                params["cursor"] = data["next_cursor"]
                assert not json.loads(fn(**(params | dict(aliases=[]))))["ok"]
            assert len(rows) == data["total"] == 7
            assert len({tuple(x["related"]["after"]["paragraphs"]) for x in rows}) == 7
            assert path.read_text("utf8") == core
    finally:
        if mcp_server._review_bundle:
            mcp_server._review_bundle[2].close()
