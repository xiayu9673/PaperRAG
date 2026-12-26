import pytest

from paper_rag import review_batch
from paper_rag.feedback import InputProblem
from paper_rag.research.catalog import Scope
from paper_rag.review_index import ReviewIndex
from tests.test_review_batch import draft, revise
from tests.test_review_core import review as review
from tests.test_review_core import write


@pytest.fixture
def scoped(review):
    idx = ReviewIndex(review.engine, review)
    try:
        yield Scope(review.engine, review, idx, "甲")
    finally:
        idx.close()


def test_revocation_and_index_repair(scoped):
    s = scoped
    for p in ["甲", "乙"]:
        draft(s.core, "同名.txt", p + "地", project=p)
    assert not s.engine.sync_primary().errors
    item = review_batch.preview(s.core, s.index, "甲")["items"][0]
    assert s.catalog("primary").status("同名.txt")["state"] == "draft"
    result = review_batch.publish_item(s.core, s.index, dict(item, project="甲", confirmed=True))
    cat = s.catalog("primary")
    info = cat.status("同名.txt")
    assert info["state"] == "ready" and info["review_version"] == result["published_id"]
    assert info["edition"] == "confirmed"
    with pytest.raises(InputProblem, match="同号"):
        cat.resolve(doc_id=info["doc_id"])
    other = s.engine.primary_store.list_documents(project="乙")[0]
    with pytest.raises(InputProblem, match="没有找到"):
        cat.resolve(doc_id=other["doc_id"], edition="original")
    with s.index.store._lock, s.index.store._conn:
        s.index.store._conn.execute("DELETE FROM chunks_fts")
    assert s.catalog("primary").status("同名.txt")["state"] == "pending_index"
    s.index.refresh("甲", "同名.txt")
    assert s.catalog("primary").status("同名.txt")["state"] == "ready"
    opened = s.core.handle("open", dict(project="甲", rel_path="同名.txt"))
    scope = dict(project="甲", rel_path="同名.txt", version=opened["version"])
    revise(s.core, scope, "另一种写法")
    assert s.catalog("primary").status("同名.txt")["review_version"] == result["published_id"]
    s.core.handle("unconfirm", scope)
    assert s.catalog("primary").status("同名.txt")["edition"] == "original"
    with pytest.raises(InputProblem):
        s.catalog("primary").resolve("同名.txt", revision=info["revision"])


def test_invalid_project(scoped):
    s = scoped
    s.ensure()
    with pytest.raises(InputProblem):
        s.ensure("乙")
    original = s.roots["primary"]
    original.rename(original.with_name("丙"))
    original.mkdir()
    with pytest.raises(InputProblem):
        s.ensure()
    assert s.closed


def tools(s):
    import json

    from paper_rag.research.tools import Local, server

    fns = {t.name: t.fn for t in server(s.project, Local(s))._tool_manager.list_tools()}

    def call(name, **kw):
        x = json.loads(fns[name](**kw))
        assert x.get("ok") is not False, x
        return x

    return call, fns


def test_tools(scoped):
    import json

    s = scoped
    file, _ = draft(s.core, "同名.txt", "本村")
    draft(s.core, "同名.txt", "外村", project="乙")
    write(s.core, "记录：共同询价，仍需查票据。", "笔记.txt")
    (s.roots["theory"] / "a.md").write_text("# 综述\n协同议事材料\n\n# 讨论\n共同询价\n", "utf8")
    assert not s.engine.sync_primary().errors
    s.engine.sync_theory()
    call, f = tools(s)
    assert "sync_knowledge_base" not in f and "add_kb_gap" not in f
    assert call("list_primary_projects")["projects"] == ["甲"]
    assert call("list_kb_overview")["primary"]["sources"] == 2
    assert call("kb_status")["theory"]["files"] == 1
    assert call("list_primary_sources")["total_count"] == 2
    assert call("list_theory_sources")["total_count"] == 1
    assert not call("list_kb_gaps")["items"]
    assert not json.loads(f["list_primary_sources"](project="乙"))["ok"]
    assert call("search_theory", query="共同询价", mode="keyword")["hits"]
    assert call("get_document_outline", kb="theory", relative_path="a.md")["sections"]
    item = next(
        x for x in review_batch.preview(s.core, s.index, "甲")["items"] if x["rel_path"] == file.name
    )
    assert review_batch.publish_item(s.core, s.index, dict(item, project="甲", confirmed=True))[
        "indexed"
    ]
    hit = call("search_primary", queries=["本村", "桥边"], mode="keyword", exact_phrase="本村")["hits"][
        0
    ]
    assert hit["edition"] == "confirmed" and hit["questions"] == [1, 2]
    assert "本村" in hit["text"] and "外村" not in hit["text"]
    from paper_rag.research.reading import pin

    assert "本村" in str(call("get_chunk_context", **pin(hit), chunk_index=hit["chunk_index"]))
    assert "本村" in str(call("read_document_excerpt", **pin(hit)))
    assert not call("search_primary", query="本村", exclude_doc_filter="同名", mode="keyword")["hits"]
    assert "本村" not in str(call("search_primary", query="本村", mode="keyword", edition="original"))
    file.write_text("已换稿", encoding="utf8")
    assert not json.loads(f["read_document_excerpt"](**pin(hit)))["ok"]

    # Writable local --project mode supports project-scoped gaps while blocking cross-project gaps
    from paper_rag.research.tools import Local, server

    wf = {t.name: t.fn for t in server(s.project, Local(s, write=True), write=True)._tool_manager.list_tools()}
    assert "add_kb_gap" in wf and "update_kb_gap" in wf and "sync_knowledge_base" not in wf
    other_gap = s.db.add_gap(kb="primary", project="乙", title="乙项目私密缺口")
    own_gap = json.loads(wf["add_kb_gap"](kb="primary", title="甲项目待补访谈"))
    assert own_gap["ok"] is True and own_gap["item"]["project"] == "甲"
    upd_own = json.loads(wf["update_kb_gap"](gap_id=own_gap["item"]["id"], status="done"))
    assert upd_own["ok"] is True and upd_own["item"]["status"] == "done"
    upd_other = json.loads(wf["update_kb_gap"](gap_id=other_gap["id"], status="done"))
    assert upd_other["ok"] is False
