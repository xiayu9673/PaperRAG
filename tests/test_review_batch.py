"""Publication checks use isolated libraries and fabricated transcripts."""
import json
import sqlite3
import time
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from paper_rag.review_core import ReviewCore
from paper_rag.review_index import ReviewIndex
from paper_rag.web_server import create_app
from tests.test_mcp_confirmed_edition import _tools
from tests.test_review_core import apply, review, write
from tests.test_review_pipeline import make_engine, post


def draft(core, name, corrected, *, project="甲", pending=False):
    file, scope, turns = write(core, "受访者：清合社区在桥边。", name, project)
    base = dict(scope, segment_id=turns[0]["id"], type="entity")
    core.handle("propose", dict(base, original="清合社区", suggestion=corrected))
    apply(core, scope, core.handle("open", scope)["proposals"][0])
    if pending:
        core.handle("propose", dict(base, original="桥边", suggestion="尚未确认地名"))
    return file, scope


def revise(core, scope, suggestion):
    proposal = core.handle("open", scope)["proposals"][0]
    apply(core, scope, proposal, "pending")
    apply(core, scope, proposal, suggestion=suggestion)


def plan(client, project="甲"):
    return {item["rel_path"]: item for item in post(client, "publish_preview", {"project": project})["items"]}


def request(item, project="甲", **kwargs):
    body = {k: item[k] for k in ("rel_path", "stamp", "repair_id") if k in item}
    return dict(body, project=project, confirmed=True, **kwargs)


@pytest.fixture
def studio(review):
    with TestClient(create_app(engine=review.engine)) as client:
        yield review, client


def test_batch_search_fresh_and_cached_reader(studio):
    core, client = studio
    file, scope = draft(core, "访谈/一.docx", "清河社区", pending=True)
    other, _ = draft(core, "二.txt", "莲花渡口")
    before = [f.read_bytes() for f in (file, other)]
    draft(core, "三.txt", "不能跨项目", project="乙")
    write(core, "打开过但未校对。", "空白稿.txt")
    core.store.upsert_annotation(kb="primary", project="甲", relative_path=scope["rel_path"],
                                 ai_summary="旧摘要", note="人工备注")
    assert not core.engine.sync_primary().errors
    reader = ReviewIndex(core.engine, ReviewCore(core.engine))
    try:
        items = plan(client)
        assert set(items) == {"访谈/一.docx", "二.txt", "空白稿.txt"}
        assert items["空白稿.txt"]["reason"] and "stamp" not in items["空白稿.txt"]
        assert not core.published_keys() and items["访谈/一.docx"]["pending"] == 1
        first = request(items["访谈/一.docx"])
        assert client.post("/api/review/publish_item", json=first).status_code == 400
        first["include_pending"] = True
        version = post(client, "publish_item", first)["published_id"]
        assert not client.post("/api/review/publish_item", json=first).is_success
        opts = dict(project="甲", top_k=10, mode="semantic", query="渡口",
                    query_vec=core.engine.embedder.embed_query("渡口"))
        reader.search(**opts)
        second = post(client, "publish_item", request(items["二.txt"]))
        assert second["indexed"] and second["published_id"] != version
        assert len(core.published_keys()) == 2
        assert {h.review_version for h in reader.search(**opts) if h.review_version} == {
            version, second["published_id"]}
        for word in ("清河社区", "莲花渡口"):
            hits = client.post("/api/search", json=dict(kb="primary", project="甲", query=word,
                               exact_phrase=word, mode="keyword", rerank=False)).json()["hits"]
            assert hits and all(h["review_version"] for h in hits)
        assert not reader.search(project="甲", query="尚未确认地名", mode="keyword", top_k=2,
                                 exact_phrase="尚未确认地名")
        assert core.handle("open", scope)["pending"] == 1
        assert [f.read_bytes() for f in (file, other)] == before
        assert all("reason" in i for i in plan(client).values())
        ann = core.store.get_annotation("primary", scope["rel_path"], "甲")
        assert not ann["ai_summary"] and ann["note"] == "人工备注"
        assert "旧摘要" in core.export(dict(scope, format="md", target="history"))[1].decode()
        # A subsequent correction changes the same source version. Replace the old hit.
        revise(core, scope, "碧水社区")
        changed = plan(client)[scope["rel_path"]]
        assert changed["published"] and changed["stamp"]
        again = post(client, "publish_item", request(changed, include_pending=True))
        assert again["indexed"] and again["published_id"] != version
        assert not reader.search(project="甲", query="清河社区", mode="keyword", top_k=2, exact_phrase="清河社区")
        assert reader.search(project="甲", query="碧水社区", mode="keyword", top_k=2, exact_phrase="碧水社区")
    finally:
        reader.close()


def test_stale_plan_isolation_and_mount(studio):
    core, client = studio
    assert plan(client) == {}
    file, scope = draft(core, "一.txt", "清河村")
    draft(core, "一.txt", "另一稿", project="乙")
    mounted, _ = draft(core, "外部访谈.txt", "山谷", project="外部")
    saved = mounted.read_bytes()
    item = plan(client)["一.txt"]
    url = "/api/review/publish_item"
    assert not client.post(url, json=request(item, "乙")).is_success
    assert not client.post(url, json=request(item), headers={"Origin": "https://evil.invalid"}).is_success
    assert not client.post(url, json={**request(item), "confirmed": False}).is_success
    core.handle("check", dict(scope, segment_id="S000001", checked=True))
    assert not client.post(url, json=request(item)).is_success
    item = plan(client)["一.txt"]
    revise(core, scope, "新版本")
    assert not client.post(url, json=request(item)).is_success
    item = plan(client)["一.txt"]
    file.write_text("已改动的原件", encoding="utf8")
    assert not client.post(url, json=request(item)).is_success
    assert plan(client)["一.txt"]["reason"] and not core.published_keys()
    file.unlink()
    assert plan(client)["一.txt"]["reason"]
    assert post(client, "publish_item", request(plan(client, "外部")[mounted.name], "外部"))["indexed"]
    assert mounted.read_bytes() == saved


def test_retry_index_only_and_revoked_versions(studio):
    core, client = studio
    _, scope = draft(core, "一.txt", "修复地名")
    draft(core, "二.txt", "其他地名")
    items = plan(client)
    with patch.object(core.engine.embedder, "embed_documents", side_effect=RuntimeError("private")):
        failed = post(client, "publish_item", request(items["一.txt"]))
    assert not failed["indexed"] and "private" not in str(failed)
    assert post(client, "publish_item", request(items["二.txt"]))["indexed"]
    retry = request(plan(client)["一.txt"])
    assert retry["repair_id"] == failed["published_id"]
    # A retry must not publish a later unconfirmed edit.
    revise(core, scope, "另一次修改")
    assert post(client, "publish_item", retry) == dict(failed, indexed=True)
    assert core.handle("open", scope)["dirty"]
    assert core.published("甲", "一.txt")["segments"][0]["corrected"].startswith("修复地名")
    post(client, "unconfirm", scope)
    assert not client.post("/api/review/publish_item", json=retry).is_success
    assert not core.published("甲", "一.txt")


def test_index_missing_rows_recovered_without_republication(studio):
    core, client = studio
    draft(core, "访谈.txt", "新村")
    item = plan(client)["访谈.txt"]
    with patch("paper_rag.review_index.ReviewIndex._put", return_value=None):
        failed = post(client, "publish_item", request(item))
    assert not failed["indexed"]
    db = sqlite3.connect(core.engine.config.index_dir / "corrected.db")
    try:
        for damage in ("DELETE FROM chunks_fts", "UPDATE chunks SET embedding=x''", "DELETE FROM chunks"):
            retry = request(plan(client)["访谈.txt"])
            assert post(client, "publish_item", retry) == dict(failed, indexed=True)
            assert plan(client)["访谈.txt"]["reason"] == "已发布，可检索"
            with db:
                db.execute(damage)
        assert post(client, "publish_item", request(plan(client)["访谈.txt"]))["indexed"]
    finally:
        db.close()


def test_long_review_stream_and_stale_replay(studio):
    core, client = studio
    draft(core, "长访谈.txt", "新社区")
    body = request(plan(client)["长访谈.txt"], progressive=True)
    embed = core.engine.embedder.embed_documents

    def slow(texts, progress_cb):
        progress_cb(dict(event="embedding", done=8, total=16, text="不可外发"))
        time.sleep(1.3)
        return embed(texts)

    with patch.object(core.engine.embedder, "embed_documents", slow):
        response = client.post("/api/review/publish_item", json=body)
    frames = [json.loads(line) for line in response.text.splitlines()]
    assert frames[0] == {"phase": "preview", "done": 8, "total": 16}
    assert frames[-1]["indexed"] and "不可外发" not in response.text
    response = client.post("/api/review/publish_item", json=body)
    assert response.json()["user_message"] and "indexed" not in response.json()
    assert core.published("甲", "长访谈.txt")["version"] == frames[-1]["published_id"]


def test_batch_visible_to_already_connected_read_only_assistant(studio, monkeypatch):
    from paper_rag import mcp_server

    core, client = studio
    draft(core, "甲.txt", "枫树湾", pending=True)
    draft(core, "乙.txt", "白沙渡")
    assert not core.engine.sync_primary().errors
    other = make_engine(core.engine.config.config_path)
    monkeypatch.setattr(mcp_server, "_engine", other)
    monkeypatch.setattr(mcp_server, "_review_bundle", None)
    try:
        tools = _tools(read_only=True, monkeypatch=monkeypatch)

        def documents():
            return json.loads(tools["list_primary_sources"](project="甲"))["documents"]

        assert len(documents()) == 2 and not any(d["has_confirmed_edition"] for d in documents())
        for item in plan(client).values():
            assert post(client, "publish_item", request(item, include_pending=True))["indexed"]
        # The already-open assistant should see the persisted index without building it on read.
        with patch.object(ReviewIndex, "_put", side_effect=AssertionError("unexpected index rebuild")):
            found = documents()
            assert len(found) == 2 and all(d["has_confirmed_edition"] for d in found)
            for d in found:
                word = {"甲.txt": "枫树湾", "乙.txt": "白沙渡"}[d["relative_path"]]
                args = dict(query=word, exact_phrase=word, project="甲")
                hit = tools["search_primary"](**args, edition="confirmed")
                assert word in hit and d["confirmed_review_version"] in hit
                auto_hit = tools["search_primary"](**args)
                assert word in auto_hit and d["confirmed_review_version"] in auto_hit
                assert "未检索到" in tools["search_primary"](**args, edition="original")
                context = tools["get_chunk_context"](
                    kb="primary", doc_id=d["confirmed_doc_id"], chunk_index=0,
                    edition="confirmed", review_version=d["confirmed_review_version"],
                )
                assert word in context and "尚未确认地名" not in context
    finally:
        if mcp_server._review_bundle:
            mcp_server._review_bundle[2].close()
        other.close()
