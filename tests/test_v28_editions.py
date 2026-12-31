"""Numeric reading must establish one live source across two independent indexes."""

import ast
import asyncio
import json
import re

import pytest

from paper_rag import mcp_server
from tests.test_review_batch import draft, revise
from tests.test_review_core import apply, write
from tests.test_review_core import review as review

READ = "read_document_excerpt"
CONTEXT = "get_chunk_context"
OUTLINE = "get_document_outline"
ID = dict(kb="primary", doc_id=15)


def _next_id(store, number):
    # Exercise a real, non-initial ID without generating fourteen filler files.
    with store._lock, store._conn:
        store._conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('documents',?)", (number - 1,))


@pytest.fixture
def library(review, monkeypatch):
    engine = review.engine
    monkeypatch.setattr(mcp_server, "_engine", engine)
    monkeypatch.setattr(mcp_server, "_review_bundle", None)
    monkeypatch.setenv("PAPER_RAG_MCP_READ_ONLY", "1")
    index = mcp_server.get_review_bundle()[1]
    for store in (engine.primary_store, engine.theory_store, index.store):
        _next_id(store, 15)
    try:
        yield review, index
    finally:
        index.close()


def _servers():
    return [
        {tool.name: tool.fn for tool in mcp_server.create_server(project)._tool_manager.list_tools()}
        for project in (None, "甲")
    ]


def _long_draft(core):
    text = "说话人 1 00:01:00\n清合社区还没有动工。\n" + "".join(
        f"说话人 2 00:02:{n:02d}\n第{n}次会上" + "仅讨论到场情况，未作决定。" * 5 + "\n" for n in range(15)
    )
    path, scope, turns = write(core, text, "资料/记录.txt")
    core.handle(
        "propose",
        dict(scope, segment_id=turns[0]["id"], type="entity", original="清合社区", suggestion="清河社区"),
    )
    apply(core, scope, core.handle("open", scope)["proposals"][0])
    assert not core.engine.sync_primary().errors
    return path, scope


def _publish(core, index, scope):
    version = core.handle("confirm", scope)["published_id"]
    index.refresh(scope["project"], scope["rel_path"])
    return version


def _json(f, name, **args):
    return json.loads(f[name](**({"max_bytes": 8192} | args)))


def _reject(f, name, **args):
    result = _json(f, name, **args)
    assert result["ok"] is False and not ({"parts", "document", "source"} & result.keys())


def test_auto_read_uses_live_confirmation_and_text_continuation(library):
    core, index = library
    path, scope = _long_draft(core)
    original = path.read_bytes()
    general, locked = _servers()
    for f in (general, locked):
        before = _json(f, READ, **ID)
        assert before["source"]["edition"] == "original"
        assert "清合社区" in str(before) and "清河社区" not in str(before)
    version = _publish(core, index, scope)
    for f in (general, locked):
        doc = _json(f, OUTLINE, **ID)["document"]
        assert doc["edition"] == "confirmed" and doc["review_version"] == version
        assert doc["relative_path"] == scope["rel_path"] and doc["doc_id"] == 15
        raw = _json(f, OUTLINE, **ID, edition="original")["document"]
        assert raw["revision"] == before["source"]["revision"] != doc["revision"]
        for name, extra in [(READ, {}), (CONTEXT, dict(chunk_index=0, revision=doc["revision"]))]:
            data = _json(f, name, **ID, **extra)
            assert data["project"] == "甲"
            assert all(
                data["source"][k] == doc[k] for k in ("relative_path", "edition", "revision", "layout")
            )
            assert "清河社区" in str(data) and "清合社区" not in str(data)
        _reject(f, READ, **ID, revision=raw["revision"])
        _reject(f, READ, **ID, edition="original", revision=doc["revision"])
        _reject(f, READ, **ID, edition="confirmed", revision=raw["revision"])
        _reject(f, READ, **ID, layout=raw["layout"])
        _reject(f, OUTLINE, **ID, relative_path=scope["rel_path"])
        _reject(f, OUTLINE, **ID, revision=doc["revision"][:14])
        _reject(f, READ, **ID, project="乙")
        _reject(f, CONTEXT, **ID, chunk_index=0, revision="wrong")
        _reject(f, OUTLINE, **ID, project="乙")
        quote = dict(quote="清河社区还没有动工。", relative_path=scope["rel_path"])
        results = json.loads(
            f["verify_quotes"](
                project="甲",
                quotes=[
                    dict(quote, revision=raw["revision"]),
                    dict(quote, review_version="wrong"),
                    dict(quote, doc_id=15),
                ],
            )
        )
        assert results["verified"] == 0
    _reject(locked, CONTEXT, **ID, chunk_index=0)  # Existing locked-client guard.
    for name, extra in [(READ, dict(limit=1)), (CONTEXT, dict(chunk_index=0))]:
        legacy = general[name](**ID, **extra)
        assert legacy.startswith("# ") and scope["rel_path"] in legacy
        assert all(v in legacy for v in ("edition=confirmed", doc["revision"], version, "清河社区"))
        original_out = general[name](**ID, **extra, edition="original")
        assert "edition=original" in original_out and raw["revision"] in original_out
        assert "清合社区" in original_out and "清河社区" not in original_out
        for invalid in [dict(review_version="wrong"), dict(edition="original", review_version=version)]:
            _reject(general, name, **ID, **extra, **invalid)
        if name == READ:
            call = re.search(r"read_document_excerpt\(.*\)", legacy)[0]
            kwargs = {
                arg.arg: ast.literal_eval(arg.value) for arg in ast.parse(call, mode="eval").body.keywords
            }
            assert kwargs["revision"] == doc["revision"] and kwargs["layout"] == doc["layout"]
            second = json.loads(general[name](**kwargs))
            assert second["parts"][0]["chunk_index"] == 1 and second["layout_checked"]
    assert path.read_bytes() == original


def test_numeric_read_across_mcp_transport_and_separate_id_spaces(library):
    core, index = library
    # The only raw ID is 15, but the same source has a different confirmed ID.
    with index.store._lock, index.store._conn:
        index.store._conn.execute("UPDATE sqlite_sequence SET seq=39 WHERE name='documents'")
    _, scope = _long_draft(core)
    _publish(core, index, scope)
    theory = core.engine.config.theory_dir / "theory.md"
    theory.write_text("理论库的独立材料", encoding="utf8")
    assert not core.engine.sync_theory().errors
    for project in (None, "甲"):
        server = mcp_server.create_server(project)

        def call(name, **params):
            response = asyncio.run(server.call_tool(name, params))
            return response.content[0].text

        for number in (15, 40):
            args = dict(ID, doc_id=number)
            outline = json.loads(call(OUTLINE, **args))["document"]
            assert outline["doc_id"] == 40 and outline["edition"] == "confirmed"
            assert "清河社区" in call(READ, **args)
            assert "清河社区" in call(CONTEXT, **args, chunk_index=0, revision=outline["revision"])
            if not project:
                assert "doc_id=40" in call(READ, **args)
        wrong = dict(ID, kb="theory", max_bytes=4096)
        assert "理论库的独立材料" in call(READ, **wrong)
        assert not json.loads(call(READ, **wrong, revision=outline["revision"]))["ok"]
        assert not json.loads(call(READ, **wrong, edition="confirmed"))["ok"]
        assert not json.loads(call(READ, **ID, max_bytes=4096, edition="confirmed"))["ok"]
        assert not json.loads(call(READ, kb="primary", doc_id=40, max_bytes=4096, edition="original"))["ok"]
    core.handle("unconfirm", scope)
    for f in _servers():
        _reject(f, READ, kb="primary", doc_id=40)


@pytest.mark.parametrize("cross_project", [False, True])
def test_auto_id_collision_never_chooses_a_different_document(library, cross_project):
    core, index = library
    project = "乙" if cross_project else "甲"
    other_name = "同名.txt" if cross_project else "另一份.txt"
    write(core, "原件甲号内容", "同名.txt")
    assert not core.engine.sync_primary().errors
    _, scope = draft(core, other_name, "异件确认稿", project=project)
    assert not core.engine.sync_primary().errors
    version = _publish(core, index, scope)
    general, locked = _servers()
    for f in (general, locked):
        for name, extra in [(READ, {}), (OUTLINE, {}), (CONTEXT, dict(chunk_index=0, revision="old"))]:
            for options in [{}, {"project": "甲"}]:
                denied = _json(f, name, **ID, **extra, **options)
                assert not denied["ok"] and "同号" in denied["error"]
                assert other_name not in str(denied) and "异件确认稿" not in str(denied)
        assert "原件甲号内容" in str(_json(f, READ, **ID, edition="original"))
        if cross_project:
            _reject(f, READ, **ID, project="甲", edition="confirmed")
        else:
            assert "异件确认稿" in str(_json(f, READ, **ID, edition="confirmed"))
    assert "同号" in general[READ](**ID)
    assert "同号" in general[CONTEXT](**ID, chunk_index=0)
    assert "异件确认稿" in general[READ](**ID, edition="confirmed", review_version=version)
    assert "异件确认稿" not in general[READ](**ID, edition="original", review_version=version)
    _reject(locked, READ, **ID, project="乙", edition="confirmed")


def test_auto_paging_republication_and_withdrawal(library):
    core, index = library
    _, scope = _long_draft(core)
    first_version = _publish(core, index, scope)
    general, locked = _servers()
    retries = []
    for f in (general, locked):
        outline = _json(f, OUTLINE, **ID, max_bytes=1600)
        assert outline["next_cursor"]
        follow = _json(f, OUTLINE, **ID, cursor=outline["next_cursor"])
        assert follow["offset"] == len(outline["sections"])
        result = _json(f, READ, **ID, max_bytes=1600)
        pin = result["source"]
        retry = dict(ID, revision=pin["revision"], layout=pin["layout"], cursor=result["next_cursor"])
        assert retry["cursor"] and _json(f, READ, **retry)["parts"] != result["parts"]
        for changes in [dict(revision=None), dict(limit=2), dict(edition="original"), dict(layout="old")]:
            _reject(f, READ, **(retry | changes))
        retries.append((f, retry, outline["next_cursor"]))
    revise(core, scope, "清桥社区")
    core.handle("confirm", scope)
    for f, retry, _ in retries:
        _reject(f, READ, **ID)  # Pending index must not select the earlier edition or the raw text.
        _reject(f, READ, **retry)
    index.refresh("甲", scope["rel_path"])
    for f, retry, outline_cursor in retries:
        _reject(f, READ, **retry)
        _reject(f, OUTLINE, **ID, cursor=outline_cursor)
        current = _json(f, READ, **ID)
        assert "清桥社区" in str(current) and "清河社区" not in str(current)
    _reject(general, READ, **ID, review_version=first_version)
    latest = _json(general, OUTLINE, **ID)["document"]
    core.handle("unconfirm", scope)
    for f, retry, _ in retries:
        _reject(f, READ, **retry)
        _reject(f, READ, **ID, revision=latest["revision"])
        _reject(f, OUTLINE, **ID, edition="confirmed")
        raw = _json(f, READ, **ID)
        assert raw["source"]["edition"] == "original" and "清合社区" in str(raw)
    _reject(general, READ, **ID, review_version=latest["review_version"])


def test_replacement_and_mid_read_revocation_do_not_return_stale_text(library, monkeypatch):
    core, index = library
    path, scope = _long_draft(core)
    _publish(core, index, scope)
    general, locked = _servers()
    doc = _json(general, OUTLINE, **ID)["document"]
    read = index.store.read_document_excerpt

    def withdraw(**kwargs):
        result = read(**kwargs)
        core.handle("unconfirm", scope)
        return result

    with monkeypatch.context() as m:
        m.setattr(index.store, "read_document_excerpt", withdraw)
        assert "清河社区" not in general[READ](**ID)
    _publish(core, index, scope)
    path.write_text("这一份完全不同。", encoding="utf8")
    for f in (general, locked):
        _reject(f, READ, **ID)
        _reject(f, READ, **ID, edition="original")
        _reject(f, READ, **ID, edition="confirmed")
    assert not core.engine.sync_primary().errors
    for f in (general, locked):
        _reject(f, READ, **ID, revision=doc["revision"])
        _reject(f, OUTLINE, **ID, edition="confirmed")
        assert "这一份完全不同" in str(_json(f, READ, **ID, edition="original"))


def test_confirmed_only_and_new_foreign_collision_during_read(library, monkeypatch):
    core, index = library
    _, scope = draft(core, "已核.txt", "青舟社区")
    _publish(core, index, scope)
    assert not core.engine.primary_store.list_documents()
    general, locked = _servers()
    for f in (general, locked):
        doc = _json(f, OUTLINE, **ID)["document"]
        assert doc["edition"] == "confirmed" and doc["doc_id"] == 15
        assert "青舟社区" in str(_json(f, READ, **ID))
        _reject(f, READ, **ID, edition="original")

    write(core, "另一个项目的原件", "未授权.txt", project="乙")
    read = index.store.read_document_excerpt

    def sync_other_project(**kwargs):
        result = read(**kwargs)
        assert not core.engine.sync_primary(project="乙").errors
        return result

    with monkeypatch.context() as m:
        m.setattr(index.store, "read_document_excerpt", sync_other_project)
        assert "同号" in general[READ](**ID)
    for f in (general, locked):
        error = _json(f, READ, **ID)
        assert not error["ok"] and "同号" in error["error"] and "未授权" not in str(error)
        assert "青舟社区" in str(_json(f, READ, **ID, edition="confirmed"))
        _reject(f, READ, **ID, edition="original", project="甲")
    assert "另一个项目的原件" in general[READ](**ID, edition="original", project="乙")


def test_numeric_legacy_text_retains_author_draft_notice(library):
    core, index = library
    _, scope = draft(core, "研究记录.txt", "青舟社区")
    assert not core.engine.sync_primary().errors
    _publish(core, index, scope)
    general, _ = _servers()
    core.engine.studio_store.upsert_annotation(
        kb="primary", project="甲", relative_path=scope["rel_path"], tags=["作者旧稿"]
    )
    for edition in ("auto", "original", "confirmed"):
        doc = _json(general, OUTLINE, **ID, edition=edition)["document"]
        assert "作者旧稿" in doc["source_notice"]
        assert doc["source_notice"] in general[READ](**ID, edition=edition)
        assert doc["source_notice"] in general[CONTEXT](**ID, edition=edition, chunk_index=0)


def test_project_search_includes_fresh_confirmed_only_sources_with_filters(library):
    core, index = library
    name = "访谈/甲组/会议.txt"
    _, scope = draft(core, name, "川湾渡口")
    _, sibling = draft(core, "访谈/乙组/会议.txt", "川湾渡口上游")
    _, other = draft(core, name, "川湾渡口未授权", project="乙")
    core.engine.studio_store.upsert_annotation(
        kb="primary", project="甲", relative_path=name, title="年度回访", tags=["已核对"]
    )
    for record in (scope, sibling, other):
        _publish(core, index, record)
    assert not core.engine.primary_store.list_documents()
    general, locked = _servers()
    options = dict(project="甲", query="川湾渡口", mode="keyword", rerank=False)
    for f in (general, locked):

        def search(**filters):
            return _json(f, "search_primary", **options, cross_interview=f is general, **filters)

        for edition in ("auto", "confirmed"):
            result = search(edition=edition)
            assert {h["relative_path"] for h in result["hits"]} == {name, sibling["rel_path"]}
            assert "未授权" not in str(result)
            for filters in (
                dict(doc_filter="年度回访"),
                dict(sub_kb="访谈/甲组"),
                dict(exact_phrase="川湾渡口在桥边"),
                dict(tag="已核对"),
                dict(doc_filter="会议", sub_kb="访谈/甲组", exact_phrase="川湾渡口"),
            ):
                (hit,) = search(edition=edition, **filters)["hits"]
                assert hit["relative_path"] == name and hit["edition"] == "confirmed"
                assert hit["revision"] and "未授权" not in hit["text"]
            for filters in (
                dict(doc_filter="无此题名"),
                dict(sub_kb="访谈/甲"),
                dict(exact_phrase="清合社区"),
                dict(doc_filter="年度回访", sub_kb="访谈/乙组"),
            ):
                assert not search(edition=edition, **filters)["hits"]
        assert not search(edition="original")["hits"]
        assert not search(edition="original", doc_filter="会议")["hits"]
        assert not search(edition="original", exact_phrase="川湾渡口")["hits"]
    core.engine.studio_store.upsert_annotation(
        kb="primary", project="甲", relative_path=name, tags=["作者旧稿"]
    )
    for f in (general, locked):
        params = dict(options, cross_interview=f is general, doc_filter="年度回访")
        assert not _json(f, "search_primary", **params)["hits"]
        (hit,) = _json(f, "search_primary", **params, source_tier="working_draft")["hits"]
        assert hit["relative_path"] == name and hit["draft_basis"] == "marked"
    core.handle("unconfirm", scope)
    for edition in ("auto", "confirmed"):
        assert not _json(
            locked, "search_primary", **options, edition=edition, sub_kb="访谈/甲组", exclude_drafts=False
        )["hits"]
